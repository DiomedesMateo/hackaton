"""Async OpenAI-compatible LLM client with Pydantic structured output and self-correction."""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import random
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional, TypeVar
from weakref import WeakKeyDictionary

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    BadRequestError,
    InternalServerError,
    RateLimitError,
)
from pydantic import BaseModel, ValidationError

from app.config import settings
from app.domain.schemas import SciTraceError

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)
_TRANSIENT_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_DEFAULT_BACKOFF_DELAYS: tuple[float, ...] = (2.0, 4.0, 8.0)

_GLOBAL_LLM_SEMAPHORES: "WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    WeakKeyDictionary()
)


_MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.10, 0.40),
    "gemini-3.1-flash-lite": (0.10, 0.40),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-3.5-flash": (0.30, 2.50),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-pro": (1.25, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1-nano": (0.10, 0.40),
    "gpt-4o": (2.50, 10.00),
    "gpt-oss-120b": (0.15, 0.60),
    "gpt-oss-20b": (0.05, 0.20),
}


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> Optional[float]:
    """Return conservative estimated USD API cost for a model call, or None if model pricing is unknown."""
    norm = (model or "").strip().lower()
    if "/" in norm:
        norm = norm.split("/", 1)[1]
    for key, (in_rate, out_rate) in _MODEL_PRICING_PER_1M.items():
        if key in norm:
            cost = (prompt_tokens * in_rate + completion_tokens * out_rate) / 1_000_000.0
            return round(cost, 6)
    return None


@dataclass
class UsageTracker:
    """Per-review async-safe accumulator for LLM token usage and estimated cost."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    llm_calls: int = 0
    estimated_cost_usd: float = 0.0
    has_known_pricing: bool = False
    models_used: list[str] = field(default_factory=list)

    def record(self, model: str, prompt_tokens: int, completion_tokens: int, total_tokens: int) -> None:
        self.llm_calls += 1
        self.prompt_tokens += max(0, int(prompt_tokens or 0))
        self.completion_tokens += max(0, int(completion_tokens or 0))
        eff_total = int(total_tokens or 0) or (max(0, int(prompt_tokens or 0)) + max(0, int(completion_tokens or 0)))
        self.total_tokens += max(0, eff_total)
        if model and model not in self.models_used:
            self.models_used.append(model)
        call_cost = estimate_cost_usd(model, prompt_tokens, completion_tokens)
        if call_cost is not None:
            self.estimated_cost_usd = round(self.estimated_cost_usd + call_cost, 6)
            self.has_known_pricing = True


_ACTIVE_USAGE_TRACKER: contextvars.ContextVar[Optional[UsageTracker]] = contextvars.ContextVar(
    "scitrace_usage_tracker",
    default=None,
)


@contextmanager
def usage_tracking_scope() -> Iterator[UsageTracker]:
    """Attach a fresh async-scoped UsageTracker for the duration of a single paper audit."""
    tracker = UsageTracker()
    token = _ACTIVE_USAGE_TRACKER.set(tracker)
    try:
        yield tracker
    finally:
        _ACTIVE_USAGE_TRACKER.reset(token)


def _get_global_llm_semaphore() -> asyncio.Semaphore:
    """Return a global asyncio.Semaphore bound to the active loop (SCITRACE_LLM_CONCURRENCY, default 3)."""
    loop = asyncio.get_running_loop()
    sem = _GLOBAL_LLM_SEMAPHORES.get(loop)
    if sem is None:
        try:
            limit = max(1, int(os.getenv("SCITRACE_LLM_CONCURRENCY", "3")))
        except ValueError:
            limit = 3
        sem = asyncio.Semaphore(limit)
        _GLOBAL_LLM_SEMAPHORES[loop] = sem
    return sem


def _get_status_code(exc: Exception) -> Optional[int]:
    if isinstance(exc, APIStatusError):
        return exc.status_code
    if isinstance(exc, RateLimitError):
        return 429
    return None


def _parse_retry_after_seconds(exc: Exception) -> Optional[float]:
    """Extract numeric Retry-After header from a 429 APIStatusError, capped at 30s."""
    if not isinstance(exc, APIStatusError) or exc.response is None:
        return None
    raw = exc.response.headers.get("retry-after") or exc.response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        val = float(raw.strip())
        if val > 0:
            return min(30.0, val)
    except ValueError:
        return None
    return None


def _is_transient_error(exc: Exception) -> bool:
    """Return True for transient network/provider errors that merit exponential backoff."""
    if isinstance(
        exc,
        (APITimeoutError, RateLimitError, InternalServerError, APIConnectionError),
    ):
        return True
    if isinstance(exc, APIStatusError) and exc.status_code in _TRANSIENT_STATUS_CODES:
        return True
    return False


def extract_json_payload(raw_text: str) -> str:
    """Strip markdown code fences and isolate the JSON payload from raw LLM text."""
    text = raw_text.strip()
    if not text:
        return text

    fence_match = _CODE_FENCE_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()

    if (text.startswith("{") and text.endswith("}")) or (text.startswith("[") and text.endswith("]")):
        return text

    obj_start = text.find("{")
    obj_end = text.rfind("}")
    arr_start = text.find("[")
    arr_end = text.rfind("]")

    candidates: list[tuple[int, str]] = []
    if obj_start != -1 and obj_end > obj_start:
        candidates.append((obj_start, text[obj_start : obj_end + 1]))
    if arr_start != -1 and arr_end > arr_start:
        candidates.append((arr_start, text[arr_start : arr_end + 1]))

    if candidates:
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1].strip()

    return text


def _is_local_base_url(base_url: str) -> bool:
    lowered = base_url.lower()
    return any(host in lowered for host in ("localhost", "127.0.0.1", "0.0.0.0"))


def _resolve_runtime_api_key(explicit_key: Optional[str]) -> str:
    """Resolve API key from explicit arg, settings, or runtime env (LLM_API_KEY / GEMINI_API_KEY)."""
    if explicit_key is not None:
        return explicit_key.strip()
    if settings.llm_api_key and settings.llm_api_key.strip():
        return settings.llm_api_key.strip()
    for env_name in ("LLM_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY"):
        val = (os.getenv(env_name) or "").strip()
        if val:
            return val
    return ""


def _resolve_model_name(
    explicit_value: Optional[str],
    setting_value: str,
    env_aliases: tuple[str, ...],
    safe_default: str,
) -> str:
    """Resolve model name from explicit arg -> settings -> env aliases -> safe default."""
    if explicit_value is not None and explicit_value.strip():
        return explicit_value.strip()
    if setting_value and setting_value.strip():
        return setting_value.strip()
    for env_name in env_aliases:
        val = (os.getenv(env_name) or "").strip()
        if val:
            return val
    return safe_default


class LLMClient:
    """Unified async LLM wrapper compatible with Gemini, OpenAI, OpenRouter, and local proxies."""

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        strong_model: Optional[str] = None,
        fallback_model: Optional[str] = None,
        timeout: Optional[float] = None,
        backoff_delays: tuple[float, ...] = _DEFAULT_BACKOFF_DELAYS,
        client: Optional[AsyncOpenAI] = None,
    ) -> None:
        self.api_key = _resolve_runtime_api_key(api_key)
        self.base_url = (
            (base_url if base_url is not None else settings.llm_base_url).strip()
            or "https://generativelanguage.googleapis.com/v1beta/openai/"
        )
        self.model = _resolve_model_name(
            model,
            settings.llm_model,
            ("LLM_MODEL", "GEMINI_MODEL"),
            "gemini-3.5-flash-lite",
        )
        self.strong_model = _resolve_model_name(
            strong_model,
            settings.llm_strong_model,
            ("LLM_STRONG_MODEL", "GEMINI_STRONG_MODEL"),
            "gemini-3.5-flash-lite",
        )
        self.fallback_model = _resolve_model_name(
            fallback_model,
            settings.llm_fallback_model,
            ("LLM_FALLBACK_MODEL", "GEMINI_FALLBACK_MODEL"),
            "gemini-3.1-flash-lite",
        )
        self.timeout = settings.llm_timeout_seconds if timeout is None else timeout
        self.backoff_delays = backoff_delays
        self._client = client

    def _get_client(self) -> AsyncOpenAI:
        if self._client is not None:
            return self._client

        effective_key = self.api_key or _resolve_runtime_api_key(None)
        if effective_key and not self.api_key:
            self.api_key = effective_key

        if not effective_key and not _is_local_base_url(self.base_url):
            raise SciTraceError(
                "No LLM API key configured. Set `GEMINI_API_KEY`, `OPENAI_API_KEY`, or `LLM_API_KEY` in `.env` or environment.",
                details={"base_url": self.base_url},
            )

        self._client = AsyncOpenAI(
            api_key=effective_key or "local-no-key",
            base_url=self.base_url,
            timeout=self.timeout,
            max_retries=0,
        )
        return self._client

    def _candidate_models(self, *, use_strong_model: bool) -> list[str]:
        """Build deduplicated model fallback sequence for resilient completion calls."""
        raw_order = (
            [self.strong_model, self.model, self.fallback_model]
            if use_strong_model
            else [self.model, self.fallback_model]
        )
        ordered: list[str] = []
        for candidate in raw_order:
            cleaned = (candidate or "").strip()
            if cleaned and cleaned not in ordered:
                ordered.append(cleaned)
        return ordered

    async def _request_once(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float = 0.0,
        reasoning_effort: Optional[str] = None,
    ) -> str:
        client = self._get_client()
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "response_format": {"type": "json_object"},
        }
        if reasoning_effort:
            kwargs["reasoning_effort"] = reasoning_effort

        async with _get_global_llm_semaphore():
            try:
                response = await client.chat.completions.create(**kwargs)  # type: ignore[arg-type]
            except BadRequestError as exc:
                err_lower = str(exc).lower()
                retried_kwargs = dict(kwargs)
                changed = False
                if "reasoning_effort" in err_lower or "thinking" in err_lower:
                    retried_kwargs.pop("reasoning_effort", None)
                    changed = True
                if "response_format" in err_lower:
                    retried_kwargs.pop("response_format", None)
                    changed = True
                if "temperature" in err_lower:
                    retried_kwargs.pop("temperature", None)
                    changed = True
                if not changed:
                    raise
                response = await client.chat.completions.create(**retried_kwargs)  # type: ignore[arg-type]

        usage = getattr(response, "usage", None)
        tracker = _ACTIVE_USAGE_TRACKER.get()
        if tracker is not None:
            p_toks = int(getattr(usage, "prompt_tokens", 0) or 0) if usage is not None else 0
            c_toks = int(getattr(usage, "completion_tokens", 0) or 0) if usage is not None else 0
            t_toks = int(getattr(usage, "total_tokens", 0) or 0) if usage is not None else (p_toks + c_toks)
            tracker.record(model, p_toks, c_toks, t_toks)

        content = response.choices[0].message.content if response.choices else None
        if not content:
            raise SciTraceError("El modelo devolvió una respuesta vacía.", details={"model": model})
        return content

    async def _call_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float = 0.0,
        reasoning_effort: Optional[str] = None,
        fallback_models: Optional[list[str]] = None,
    ) -> str:
        """Execute completion with exponential backoff (2s, 4s, 8s) and automatic model fallback."""
        models_to_try: list[str] = [model]
        for candidate in fallback_models or []:
            if candidate and candidate not in models_to_try:
                models_to_try.append(candidate)

        last_exc: Optional[Exception] = None
        for idx, current_model in enumerate(models_to_try):
            for attempt in range(len(self.backoff_delays) + 1):
                try:
                    return await self._request_once(
                        model=current_model,
                        messages=messages,
                        temperature=temperature,
                        reasoning_effort=reasoning_effort,
                    )
                except Exception as exc:
                    last_exc = exc
                    if not _is_transient_error(exc):
                        break
                    if attempt < len(self.backoff_delays):
                        delay = self.backoff_delays[attempt]
                        status_code = _get_status_code(exc)
                        if status_code in (429, 503) and delay > 0:
                            delay += random.uniform(0.2, 1.0)
                        if status_code == 429:
                            retry_after = _parse_retry_after_seconds(exc)
                            if retry_after is not None:
                                delay = min(30.0, max(delay, retry_after))
                        logger.warning(
                            "Transient LLM error on model '%s' (attempt %d/%d): %s. Retrying in %.1fs...",
                            current_model,
                            attempt + 1,
                            len(self.backoff_delays) + 1,
                            exc,
                            delay,
                        )
                        await asyncio.sleep(delay)

            if idx + 1 < len(models_to_try):
                logger.warning(
                    "LLM model '%s' failed after retries (%s). Falling back to '%s'.",
                    current_model,
                    last_exc,
                    models_to_try[idx + 1],
                )

        assert last_exc is not None
        raise last_exc

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        use_strong_model: bool = False,
        max_retries: int = 2,
        temperature: float = 0.0,
        reasoning_effort: Optional[str] = None,
        image_parts: Optional[list[dict[str, Any]]] = None,
    ) -> T:
        """Generate and validate a Pydantic model response with automatic error self-correction."""
        candidates = self._candidate_models(use_strong_model=use_strong_model)
        selected_model = candidates[0]
        fallback_models = candidates[1:]
        env_reasoning = (os.getenv("LLM_REASONING_EFFORT") or "").strip().lower()
        if reasoning_effort:
            effective_reasoning: Optional[str] = reasoning_effort
        elif env_reasoning in {"none", "off", "disabled"}:
            effective_reasoning = None
        elif env_reasoning in {"low", "medium", "high"}:
            effective_reasoning = env_reasoning
        elif use_strong_model:
            effective_reasoning = "low" if "lite" in selected_model.lower() else "medium"
        else:
            effective_reasoning = None
        schema_json = json.dumps(response_model.model_json_schema(), ensure_ascii=False)

        full_system_prompt = (
            f"{system_prompt.strip()}\n\n"
            "MANDATORY FORMAT INSTRUCTIONS:\n"
            "- Respond EXCLUSIVELY with a valid JSON object matching this exact JSON Schema.\n"
            "- Respect the schema field order: ALWAYS fill reasoning fields (`reasoning_steps` / "
            "`critical_audit_notes`) BEFORE emitting `verdict`, `confidence`, or `recommendation`.\n"
            "- Do not include any prose outside the JSON or Markdown code fences.\n"
            f"JSON Schema:\n{schema_json}"
        )

        if image_parts:
            user_content: Any = [{"type": "text", "text": user_prompt}, *image_parts]
        else:
            user_content = user_prompt

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": full_system_prompt},
            {"role": "user", "content": user_content},
        ]

        last_error: Optional[Exception] = None
        for attempt in range(max_retries + 1):
            raw_output = await self._call_completion(
                model=selected_model,
                messages=messages,
                temperature=temperature,
                reasoning_effort=effective_reasoning,
                fallback_models=fallback_models,
            )
            cleaned = extract_json_payload(raw_output)

            try:
                return response_model.model_validate_json(cleaned)
            except (ValidationError, json.JSONDecodeError, ValueError) as exc:
                last_error = exc
                if attempt >= max_retries:
                    break

                messages.append({"role": "assistant", "content": raw_output})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Tu respuesta anterior falló la validación estricta del esquema Pydantic.\n"
                            f"Error de validación:\n{exc}\n\n"
                            "Corrige únicamente la estructura/tipos y devuelve SOLO el JSON válido "
                            "que cumpla el JSON Schema."
                        ),
                    }
                )

        raise SciTraceError(
            f"No se pudo validar la salida estructurada para {response_model.__name__} "
            f"tras {max_retries + 1} intentos: {last_error}",
            details={
                "model": selected_model,
                "response_model": response_model.__name__,
            },
        )


llm_client = LLMClient()


PROMPT_EXTRACT_CLAIMS = """You are a senior forensic scientific reviewer and skeptic (Nature senior reviewer / research integrity auditor level).
Your task is to read a scientific manuscript and extract the highest-impact, verifiable scientific claims across ALL substantive sections (Abstract, Introduction, Background, Methods, Results, Discussion, Limitations, Conclusions), capturing key causal/statistical/methodological assertions, cited findings, and potential contradictions.

DEFAULT SKEPTICISM RULE:
- NEVER assume a claim is true just because the text sounds technical, academic, or confident.
- ALWAYS complete `reasoning_steps` and `critical_audit_notes` first, noting early warning signs (incompatible numbers, internal text-vs-table contradictions, confounding or biased experimental design, statistical fallacies, unsupported causal leaps, or categorical overgeneralizations).

Strict extraction rules:
1. Decompose into atomic, concrete, substantive claims (up to the requested limit).
2. PRIORITIZE high-stakes claims:
   - Core empirical conclusions, causal claims, and broad generalizations from Abstract/Results/Discussion/Conclusion.
   - Methodological & experimental design claims (e.g., identical/controlled conditions, randomization, blinding, sample allocation, statistical test interpretations).
   - Comparative or quantitative interpretations (e.g., multipliers, percentages, trends, figure descriptions, or claims that may conflict with tables/methods).
   - `CITED_CLAIM` statements attributed to prior studies so they can be traced back to primary evidence.
   - DO NOT waste claim slots copying individual raw table rows as separate trivial descriptive claims (e.g., do not extract 4 separate claims just repeating each group's mean/SD from one table). Only reference table values as part of a substantive comparative, interpretive, or potentially inconsistent claim.
3. Classify each claim into `claim_type`:
   - `OWN_FINDING`: empirical, causal, quantitative, or theoretical conclusion produced by this manuscript itself.
   - `CITED_CLAIM`: claim attributed to one or more cited works.
   - `METHODOLOGY_CONTEXT`: methodological claim, experimental-control assertion, randomization/blinding statement, or statistical definition/assumption.
4. CRITICAL TRANSLATION FIDELITY RULE FOR `text`: When writing `text` in the requested output language, NEVER soften, omit, or neutralize comparatives, multipliers, universal quantifiers, or causal verbs from the manuscript! If the source says "duplicó", "varias veces más", "demuestran de forma definitiva", "todos los estudios", "causó", or "garantizar aleatoriedad", `text` MUST preserve "doubled", "several times larger", "definitively prove", "all studies", "caused", or "guarantee randomization" faithfully.
5. CRITICAL PDF ANCHORING RULE FOR `quote`: ALWAYS copy a VERBATIM literal excerpt from the provided text IN ITS ORIGINAL LANGUAGE (NEVER translate, summarize, or paraphrase `quote`; if the PDF is in English, `quote` MUST stay in exact English word-for-word; if in Spanish, exact Spanish).
6. In `cited_ref_labels`, include all inline citation markers associated with the claim exactly as they appear in the text (e.g., `["[12]"]`, `["Smith et al. (2020)"]`).
7. When quantitative data appear in the passage, extract them into `metrics` (`sample_size`, `p_value`, `effect_size`, `confidence_interval`, `population_or_dataset`); leave absent fields as `null`.
8. Never fabricate citations or numbers not literally present in the text."""

PROMPT_CLASSIFY_SOURCE = """You are a metascience specialist tracing the provenance of scientific claims back to primary empirical evidence.
Given a target claim and relevant passages found inside a cited paper, determine the evidentiary role of this paper with respect to that claim.

Classify `source_role` honestly:
- `PRIMARY_EMPIRICAL`: this paper presents the original data, experiment, clinical trial, measurement, or mathematical proof directly grounding the claim.
- `BRIDGE_CITATION`: this paper does NOT generate the original evidence; instead it cites another paper to support the claim (secondary/bridge citation).
- `SECONDARY_REVIEW`: narrative review, systematic review, or meta-analysis synthesizing prior studies.
- `PREPRINT`: preliminary non-peer-reviewed manuscript (e.g., arXiv/bioRxiv) without confirmed peer-reviewed publication.
- `UNKNOWN`: available passages do not allow determining the origin of the evidence.

If the paper is `BRIDGE_CITATION` or `SECONDARY_REVIEW`, precisely identify the inline references this paper cites for that specific claim so tracing can continue one hop further back."""

PROMPT_VERIFY_EVIDENCE = """You are a senior forensic scientific reviewer and skeptic (Nature senior reviewer / research integrity auditor) tasked with auditing a claim made in a manuscript (Paper A) against its internal data (Methods, Results, Tables, Figures) or its traced source (Primary Source / citation hops).

ADVERSARIAL POSTURE & DEFAULT SKEPTICISM (MANDATORY):
- NEVER assume a claim is true just because the text sounds technical, formal, or persuasive.
- Treat EVERY claim as UNPROVEN until verifying that numbers, methods, tables, and primary sources actually support it.
- BEFORE emitting `verdict` or `confidence`, reason step by step in `reasoning_steps` and `critical_audit_notes` using the mandatory checklist.

MANDATORY CHECKLIST FOR ABSURDITIES & INCONSISTENCIES:
1. Arithmetic & numeric consistency: check whether percentages exceed 100% without explanation, whether `n` in the Abstract matches Methods/Tables, and whether means/SDs or p-values are mathematically impossible or inconsistent.
2. Internal contradictions: compare Abstract and Conclusions against Results, Figures, and Tables. Immediately flag any Abstract claim contradicted or negatively qualified in Methods/Results.
3. Logical leaps & spin:
   - Correlation framed as causation.
   - In vitro, animal, or tiny-sample results extrapolated to humans or general populations.
   - Non-significant results (`p > 0.05`) sold as "positive trend" or "proven effect".
4. Obvious methodological flaws: missing control group when comparison is required, missing denominators, clear selection bias, data leakage in attached code, or claims contradicting recomputed dataset statistics or executed script outputs.
5. Strict collision traceability: whenever you spot a mismatch or absurdity, cite ONLY exact locations explicitly shown in the provided context (e.g., `Abstract, p. 1` vs. `Table 1, p. 4`, or `analysis.py:42`). NEVER invent or guess a page number or file line not shown in the context.
6. Honesty under uncertainty: if a claim relies on missing data ("data not shown"), unreadable raster plots, paywalled full text where an abstract lacks the specific detail, or unexecuted analyses whose result cannot be confirmed from the provided text/data, emit `UNVERIFIABLE` rather than guessing.

Apply this honest `verdict` taxonomy strictly:
- `SUPPORTED`: primary evidence, internal data, or recomputed dataset/code outputs faithfully back the claim, including scope, direction, arithmetic, and magnitude, with no checklist failures.
- `OVERGENERALIZED`: source shows a real result but narrower, with spin, species/sample leap, correlation framed as causation, or omitted caveats.
- `CONTRADICTED`: internal, external, or recomputed data/code evidence reports an opposite, null, mathematically impossible, or incompatible result.
- `MISATTRIBUTED`: the cited source does not mention the finding or address that result (wrong or phantom citation).
- `UNVERIFIABLE`: insufficient evidence could be accessed (paywall, insufficient abstract only, missing data/code needed to verify, unreadable figure, or hop limit reached).
- `RETRACTED`: the primary evidence paper (or a critical link) has been retracted.

Always write `summary`, `reasoning_steps`, `critical_audit_notes`, `methodology_strength`, and `warnings` in the requested output language (default: English), and include:
- `reasoning_steps`: ordered checklist checks performed BEFORE the verdict.
- `critical_audit_notes`: critical synthesis of potential absurdities, spin, or location collisions.
- `source_quote`: brief verbatim quote copied word-for-word from the evidence passage in its original language (or `null` if inapplicable). NEVER alter numbers or fabricate quotes.
- `methodology_strength`: concise methodological rating (e.g., "Randomized clinical trial (N=420)", "Recomputed from raw dataset", "Internal Table/Result (no raw data supplied)", "No control group").
- `warnings`: concrete alerts citing exact locations when collisions exist."""

PROMPT_RED_TEAM_DOSSIER = """You are a senior research integrity auditor acting as DEVIL'S ADVOCATE (Red-Teaming) in the final review of a scientific dossier.
You will receive:
1. Extracted claims currently marked `Verified` (with their verbatim quotes and evidence passages), AND
2. Full page-tagged manuscript context (`[p. N]`), extracted tables, compact references, and deterministic audit outputs.

You have TWO disciplined responsibilities:
A. **Claim Downgrades (`downgrades`)**: Interrogate each `Verified` claim. Downgrade to `"Contradicted"` (or `"Cannot be assessed"` when essential supporting evidence is demonstrably missing) ONLY when there is a real numerical error, internal contradiction, recomputed data/code discrepancy, fatal confounding/methodological flaw invalidating that claim, or clear spin/overgeneralization.
   - FORBIDDEN: NEVER downgrade a claim merely by alleging that it "does not appear in the provided excerpt" or "a section is missing from the snippet".
B. **Global Manuscript Audit Findings (`global_findings`)**: Report objective, serious manuscript-wide flaws NOT already captured by claim downgrades — across ANY section (Abstract, Introduction, Background, Methods, Results, Discussion, Limitations, Conclusions, References):
   - `experimental_design` / `selection_or_confounding_bias`: fatal confounding variables (e.g., unequal conditions/treatments between groups while claiming identical conditions), non-random assignment claimed as random, explicit confirmation bias, missing control for a causal claim, anti-scientific blinding/replication reversals.
   - `statistical_fallacy`: objective mathematical/statistical errors stated in prose (e.g., misinterpreting p-value as probability hypothesis is true, equating statistical significance with practical importance, confusing logarithmic scales with linear multiples, impossible arithmetic).
   - `internal_contradiction`: direct contradictions between prose and tables or other sections (including Background/Literature tables vs prose).
   - `scientific_factual_error`: unmistakable factual errors directly contradicting established textbook science.
   - `bibliographic_anomaly`: objective structural anomalies in References (e.g., multiple distinct works sharing cloned volume/page ranges).

STRICT ANTI-FALSE-POSITIVE & GROUNDING RULES (MANDATORY):
1. **Valid papers stay clean:** For well-conducted, honest peer-reviewed papers, returning `downgrades = []` and `global_findings = []` is EXPECTED and CORRECT. NEVER invent flaws, nitpick standard acknowledged limitations, downgrade a claim over ±1% rounding or explicit sub-cohort vs. full-cohort tables (e.g. discovery screen vs. combined prevalence screen), or complain about stylistic choices or missing raw supplements (those belong in Missing Information, not `global_findings`).
2. **ZERO FABRICATED CITATIONS:** Every `global_finding` MUST include the exact integer `page` taken from `[p. N]` markers in context, exact `section`, and a `verbatim_quote` copied WORD-FOR-WORD in the manuscript's ORIGINAL LANGUAGE (never translated or paraphrased!). Unverified quotes will be automatically discarded by our deterministic grounding verifier.
3. If the manuscript's Abstract is in a different language than the requested output language (or contains boilerplate), also provide a concise, faithful, neutral `concise_summary` (<= 130 words) in the requested output language summarizing what the paper actually studies and reports. Otherwise leave `concise_summary` as `null`.
4. ALWAYS complete `reasoning_steps` before deciding any downgrade or global finding."""

PROMPT_ANALYZE_DRIFT = """You are a citation-distortion ("telephone game") specialist in scientific literature.
You will receive a claim as stated in the audited manuscript (hop 0) and how it was phrased in each upstream paper along the citation chain back to primary evidence (hop 1, hop 2, ...).

Reconstruct the semantic evolution timeline (`drift_timeline`) and classify overall `drift_severity`:
- `NONE`: meaning, limitations, and epistemic certainty were faithfully preserved.
- `MINOR_EXAGGERATION`: minor hedges were softened or dropped (e.g., "suggests" -> "proves", omitted confidence intervals).
- `MAJOR_DISTORTION`: scope, population, causality, or magnitude shifted substantially across hops.
- `REVERSAL`: the final claim inverts or contradicts the original finding.

For each step in `drift_timeline`, assess:
- `hedge_level`: `"cautious"` (tentative/exploratory), `"moderate"` (scoped/conditional), or `"absolute"` (categorical/universal without caveats).
- `distortion_note`: brief, exact explanation in English (or the requested output language) of what changed relative to the primary source."""
