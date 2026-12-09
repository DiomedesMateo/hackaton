import { useEffect, useRef } from "react";

interface GraphNode {
  x: number;
  y: number;
  vx: number;
  vy: number;
  radius: number;
  depth: number;
  tone: "slate" | "cyan";
}

const CURSOR_RADIUS = 220;
const GLOW_RADIUS = 320;
const NODE_LINK_DISTANCE = 145;
const PARALLAX_STRENGTH = 48;

export function InteractiveBackground() {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const prefersReducedMotion =
      typeof window !== "undefined" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    let width = window.innerWidth;
    let height = window.innerHeight;
    let dpr = Math.min(window.devicePixelRatio || 1, 2);
    let nodes: GraphNode[] = [];
    let rafId = 0;

    const mouse = {
      x: -9999,
      y: -9999,
      active: false,
      targetNormX: 0,
      targetNormY: 0,
      normX: 0,
      normY: 0,
    };

    const seedNodes = (w: number, h: number): GraphNode[] => {
      const area = w * h;
      const count = Math.max(54, Math.min(105, Math.floor(area / 15500)));
      const result: GraphNode[] = [];

      for (let i = 0; i < count; i++) {
        const depth = 0.45 + Math.random() * 0.65;
        const tone: GraphNode["tone"] = Math.random() < 0.32 ? "cyan" : "slate";
        result.push({
          x: Math.random() * w,
          y: Math.random() * h,
          vx: (Math.random() - 0.5) * 0.28 * depth,
          vy: (Math.random() - 0.5) * 0.28 * depth,
          radius: 1.8 + Math.random() * 1.0, // 1.8px – 2.8px
          depth,
          tone,
        });
      }
      return result;
    };

    const resize = () => {
      width = window.innerWidth;
      height = window.innerHeight;
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.floor(width * dpr);
      canvas.height = Math.floor(height * dpr);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      nodes = seedNodes(width, height);
    };

    const handleMouseMove = (e: MouseEvent) => {
      mouse.x = e.clientX;
      mouse.y = e.clientY;
      mouse.active = true;
      mouse.targetNormX = (e.clientX / Math.max(1, width) - 0.5) * 2;
      mouse.targetNormY = (e.clientY / Math.max(1, height) - 0.5) * 2;
    };

    const handleMouseLeave = () => {
      mouse.active = false;
      mouse.targetNormX = 0;
      mouse.targetNormY = 0;
    };

    const render = () => {
      ctx.clearRect(0, 0, width, height);

      mouse.normX += (mouse.targetNormX - mouse.normX) * 0.085;
      mouse.normY += (mouse.targetNormY - mouse.normY) * 0.085;

      if (mouse.active) {
        const glow = ctx.createRadialGradient(
          mouse.x,
          mouse.y,
          0,
          mouse.x,
          mouse.y,
          GLOW_RADIUS
        );
        glow.addColorStop(0, "rgba(56, 189, 248, 0.14)");
        glow.addColorStop(0.45, "rgba(56, 189, 248, 0.05)");
        glow.addColorStop(1, "rgba(9, 9, 11, 0)");
        ctx.fillStyle = glow;
        ctx.beginPath();
        ctx.arc(mouse.x, mouse.y, GLOW_RADIUS, 0, Math.PI * 2);
        ctx.fill();
      }

      const screenPos: { x: number; y: number }[] = new Array(nodes.length);
      for (let i = 0; i < nodes.length; i++) {
        const n = nodes[i];
        if (!prefersReducedMotion) {
          n.x += n.vx;
          n.y += n.vy;

          if (n.x < -40) n.x = width + 40;
          else if (n.x > width + 40) n.x = -40;
          if (n.y < -40) n.y = height + 40;
          else if (n.y > height + 40) n.y = -40;
        }

        screenPos[i] = {
          x: n.x - mouse.normX * PARALLAX_STRENGTH * n.depth,
          y: n.y - mouse.normY * PARALLAX_STRENGTH * n.depth,
        };
      }

      ctx.lineWidth = 0.85;
      for (let i = 0; i < nodes.length; i++) {
        const a = screenPos[i];
        for (let j = i + 1; j < nodes.length; j++) {
          const b = screenPos[j];
          const dx = a.x - b.x;
          const dy = a.y - b.y;
          const distSq = dx * dx + dy * dy;
          if (distSq < NODE_LINK_DISTANCE * NODE_LINK_DISTANCE) {
            const dist = Math.sqrt(distSq);
            const alpha = (1 - dist / NODE_LINK_DISTANCE) * 0.22;
            ctx.strokeStyle = `rgba(148, 163, 184, ${alpha.toFixed(3)})`;
            ctx.beginPath();
            ctx.moveTo(a.x, a.y);
            ctx.lineTo(b.x, b.y);
            ctx.stroke();
          }
        }
      }

      for (let i = 0; i < nodes.length; i++) {
        const n = nodes[i];
        const p = screenPos[i];
        let cursorBoost = 0;

        if (mouse.active) {
          const dx = mouse.x - p.x;
          const dy = mouse.y - p.y;
          const dist = Math.sqrt(dx * dx + dy * dy);
          if (dist < CURSOR_RADIUS) {
            const factor = 1 - dist / CURSOR_RADIUS;
            cursorBoost = factor;
            const lineAlpha = 0.1 + factor * 0.35;
            ctx.lineWidth = 1.2;
            ctx.strokeStyle = `rgba(56, 189, 248, ${lineAlpha.toFixed(3)})`;
            ctx.beginPath();
            ctx.moveTo(mouse.x, mouse.y);
            ctx.lineTo(p.x, p.y);
            ctx.stroke();
          }
        }

        const baseAlpha =
          n.tone === "cyan"
            ? Math.min(0.92, 0.56 + n.depth * 0.09 + cursorBoost * 0.25)
            : Math.min(0.88, 0.45 + n.depth * 0.12 + cursorBoost * 0.28);

        ctx.fillStyle =
          n.tone === "cyan" || cursorBoost > 0.35
            ? `rgba(56, 189, 248, ${baseAlpha.toFixed(3)})`
            : `rgba(148, 163, 184, ${baseAlpha.toFixed(3)})`;

        ctx.beginPath();
        ctx.arc(p.x, p.y, n.radius + cursorBoost * 0.9, 0, Math.PI * 2);
        ctx.fill();
      }

      if (!prefersReducedMotion) {
        rafId = window.requestAnimationFrame(render);
      }
    };

    resize();
    render();

    window.addEventListener("resize", resize);
    window.addEventListener("mousemove", handleMouseMove, { passive: true });
    window.addEventListener("mouseleave", handleMouseLeave);

    return () => {
      window.cancelAnimationFrame(rafId);
      window.removeEventListener("resize", resize);
      window.removeEventListener("mousemove", handleMouseMove);
      window.removeEventListener("mouseleave", handleMouseLeave);
    };
  }, []);

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      className="pointer-events-none fixed inset-0 z-0"
    />
  );
}
