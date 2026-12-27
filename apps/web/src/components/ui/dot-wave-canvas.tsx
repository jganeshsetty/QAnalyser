import * as React from "react";
import type { ThemePreference } from "../../lib/theme";
import { cn } from "../../lib/utils";

export interface DotWaveCanvasProps {
  theme: ThemePreference;
  className?: string;
}

/**
 * Dramatic, smoothly rising 3D dot-matrix wave peak inspired by the Swarm AI hero.
 * Built with pure Canvas 2D perspective projection (0 KB extra deps):
 * - Sweeping mountain crest rises cleanly from bottom-left toward upper-right.
 * - Delicate contour lines connect crest ridges for true 3D surface depth.
 * - High-contrast white/silver dots on obsidian (#000000) in Dark mode,
 *   crisp charcoal/black dots on alabaster (#F6F6F4) in Light mode.
 * - Pauses when tab is hidden; renders one crisp static frame under reduced motion.
 */
export function DotWaveCanvas({ theme, className }: DotWaveCanvasProps) {
  const canvasRef = React.useRef<HTMLCanvasElement>(null);
  const pointerRef = React.useRef({ x: 0, y: 0, tx: 0, ty: 0 });
  const themeRef = React.useRef<ThemePreference>(theme);
  themeRef.current = theme;

  React.useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const prefersReduced =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

    let rafId = 0;
    let width = 0;
    let height = 0;
    let dpr = 1;
    const originMs = performance.now();

    const resize = () => {
      const rect = canvas.getBoundingClientRect();
      width = Math.max(1, rect.width);
      height = Math.max(1, rect.height);
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.floor(width * dpr);
      canvas.height = Math.floor(height * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };

    const drawFrame = (tSec: number) => {
      const isDark = themeRef.current === "dark";
      const bg = isDark ? "#000000" : "#F5F5F2";
      const rgb = isDark ? "255, 255, 255" : "9, 9, 11";

      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, width, height);

      const p = pointerRef.current;
      p.x += (p.tx - p.x) * 0.055;
      p.y += (p.ty - p.y) * 0.055;

      const isMobile = width < 640;
      const cols = isMobile ? 44 : 78;
      const rows = isMobile ? 30 : 48;

      const fov = isMobile ? 460 : 690;
      const camZ = 440;
      const camY = -105 + p.y * 34;
      const horizonY = height * (isMobile ? 0.56 : 0.64);
      const centerX = width * (isMobile ? 0.52 : 0.56) + p.x * 42;

      // Travelling swell factor so the peak visibly lifts, rolls, and rises smoothly.
      const liftPulse = 0.88 + Math.sin(tSec * 0.72) * 0.16;

      // Store row screen coordinates to draw subtle contour lines across the crest.
      const projectedRowX = new Float32Array(cols);
      const projectedRowY = new Float32Array(cols);
      const projectedVisible = new Uint8Array(cols);

      for (let r = rows - 1; r >= 0; r--) {
        const zNorm = r / (rows - 1); // 0 = nearest foreground, 1 = far ridge
        const worldZ = -195 + zNorm * 790;
        const depth = camZ + worldZ;
        if (depth <= 12) continue;

        const scale = fov / depth;
        let lineDrawn = false;
        ctx.beginPath();

        for (let c = 0; c < cols; c++) {
          const xNorm = c / (cols - 1) - 0.5;
          const worldX = xNorm * 1120;

          // Dramatic diagonal climbing slope rising from left foreground into a tall upper-right peak.
          const diagonalSlope = (xNorm + 0.35) * 95 + (zNorm - 0.15) * 65;

          const peak1 =
            Math.exp(
              -(
                Math.pow((xNorm - 0.19) * 2.55, 2) +
                Math.pow((zNorm - 0.42) * 2.4, 2)
              ),
            ) *
            285 *
            liftPulse;

          const peak2 =
            Math.exp(
              -(
                Math.pow((xNorm + 0.18) * 3.1, 2) +
                Math.pow((zNorm - 0.68) * 2.9, 2)
              ),
            ) *
            155 *
            (0.92 + Math.cos(tSec * 0.55) * 0.12);

          const crestWave =
            Math.sin(xNorm * 6.8 - tSec * 0.9 + zNorm * 3.6) * 32 +
            Math.cos(zNorm * 8.4 - tSec * 0.62 - xNorm * 2.6) * 22;

          // Invert Y so higher elevation rises UP the screen.
          const elevation = peak1 + peak2 + Math.max(0, diagonalSlope * 0.45) + crestWave;
          const worldY = -elevation + 110;

          const sx = centerX + worldX * scale;
          const sy = horizonY + (worldY - camY) * scale;

          projectedRowX[c] = sx;
          projectedRowY[c] = sy;
          const inBounds = sx >= -16 && sx <= width + 16 && sy >= -16 && sy <= height + 16;
          projectedVisible[c] = inBounds ? 1 : 0;

          if (c === 0) {
            ctx.moveTo(sx, sy);
          } else {
            ctx.lineTo(sx, sy);
          }
          if (inBounds) lineDrawn = true;
        }

        // Faint hairline contour mesh threads along ridge lines.
        if (lineDrawn && r % 2 === 0) {
          const ridgeLineAlpha = (isDark ? 0.11 : 0.09) * (1 - zNorm * 0.65);
          ctx.strokeStyle = `rgba(${rgb}, ${ridgeLineAlpha.toFixed(3)})`;
          ctx.lineWidth = 0.75;
          ctx.stroke();
        }

        // Render crisp circular dots scaling cleanly with peak elevation and perspective.
        for (let c = 0; c < cols; c++) {
          if (!projectedVisible[c]) continue;
          const xNorm = c / (cols - 1) - 0.5;
          const sx = projectedRowX[c]!;
          const sy = projectedRowY[c]!;

          // Height proxy from screen height relative to baseline.
          const heightFactor = Math.max(0, Math.min(1, (horizonY + 120 - sy) / (height * 0.78)));
          const depthFade = 1 - Math.pow(zNorm, 1.45) * 0.62;
          const edgeFade = Math.max(0.15, 1 - Math.abs(xNorm) * 1.15);

          const alpha = Math.max(
            isDark ? 0.1 : 0.16,
            Math.min(
              isDark ? 0.96 : 0.92,
              (isDark ? 0.18 : 0.24) + Math.pow(heightFactor, 1.05) * (isDark ? 0.78 : 0.7),
            ) * depthFade * edgeFade,
          );
          const radius = Math.max(0.85, (0.95 + heightFactor * 2.15) * scale * 1.15);

          ctx.fillStyle = `rgba(${rgb}, ${alpha.toFixed(3)})`;
          ctx.beginPath();
          ctx.arc(sx, sy, radius, 0, Math.PI * 2);
          ctx.fill();
        }
      }

      // Tight bottom-left readability gradient only behind hero text — keeps towering wave crisp.
      const grad = ctx.createRadialGradient(
        width * 0.12,
        height * 0.86,
        width * 0.02,
        width * 0.18,
        height * 0.82,
        Math.max(width * 0.48, 360),
      );
      if (isDark) {
        grad.addColorStop(0, "rgba(0, 0, 0, 0.94)");
        grad.addColorStop(0.55, "rgba(0, 0, 0, 0.52)");
        grad.addColorStop(1, "rgba(0, 0, 0, 0)");
      } else {
        grad.addColorStop(0, "rgba(245, 245, 242, 0.96)");
        grad.addColorStop(0.55, "rgba(245, 245, 242, 0.6)");
        grad.addColorStop(1, "rgba(245, 245, 242, 0)");
      }
      ctx.fillStyle = grad;
      ctx.fillRect(0, 0, width, height);
    };

    const tick = (now: number) => {
      if (document.hidden) {
        rafId = 0;
        return;
      }
      drawFrame((now - originMs) * 0.001);
      rafId = window.requestAnimationFrame(tick);
    };

    const startLoop = () => {
      if (prefersReduced) {
        drawFrame(1.4);
        return;
      }
      if (!rafId && !document.hidden) {
        rafId = window.requestAnimationFrame(tick);
      }
    };

    const onVisibility = () => {
      if (document.hidden) {
        if (rafId) {
          window.cancelAnimationFrame(rafId);
          rafId = 0;
        }
      } else {
        startLoop();
      }
    };

    const onPointerMove = (e: PointerEvent) => {
      const rect = canvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      pointerRef.current.tx = ((e.clientX - rect.left) / rect.width - 0.5) * 2;
      pointerRef.current.ty = ((e.clientY - rect.top) / rect.height - 0.5) * 2;
    };

    const onResize = () => {
      resize();
      if (prefersReduced) drawFrame(1.4);
    };

    resize();
    startLoop();
    window.addEventListener("resize", onResize);
    window.addEventListener("pointermove", onPointerMove, { passive: true });
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      if (rafId) window.cancelAnimationFrame(rafId);
      window.removeEventListener("resize", onResize);
      window.removeEventListener("pointermove", onPointerMove);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, []);

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      className={cn("pointer-events-none block h-full w-full", className)}
    />
  );
}
