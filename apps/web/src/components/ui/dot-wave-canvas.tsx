import * as React from "react";
import type { ThemePreference } from "../../lib/theme";
import { cn } from "../../lib/utils";

export interface DotWaveCanvasProps {
  theme: ThemePreference;
  className?: string;
}

/**
 * Fully responsive 3D perspective dot-matrix wave peak (Canvas 2D, 0 KB deps).
 * Adapts density, camera angle, spread, and peak placement smoothly across:
 * - Portrait phones (320px–480px): frames rising peak cleanly above hero copy.
 * - Landscape phones (short heights < 520px): tightens horizon so wave stays visible.
 * - Tablets & laptops (768px–1440px): sweeping diagonal peak rising to upper-right.
 * - Ultrawides (1920px+): full edge-to-edge spread with balanced dot scale.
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

      const aspect = width / Math.max(1, height);
      const isPortrait = aspect < 0.85;
      const isShort = height < 520;
      const isPhone = width < 640;
      const isUltrawide = width >= 1600;

      // Adapt grid density & horizontal spread smoothly to viewport size.
      const cols = isPhone ? 36 : isUltrawide ? 90 : width < 1024 ? 56 : 78;
      const rows = isPhone ? 26 : isShort ? 26 : isUltrawide ? 50 : 44;

      const worldSpanX = isPortrait
        ? width * 2.15
        : Math.max(1080, width * 0.92);
      const fov = isPortrait
        ? Math.max(320, width * 0.95)
        : Math.min(920, Math.max(520, width * 0.52));
      const camZ = 440;
      const camY = isPortrait ? -82 : isShort ? -95 : -105 + p.y * 30;
      const horizonY = height * (isPortrait ? 0.43 : isShort ? 0.58 : 0.62);
      const centerX = width * (isPortrait ? 0.5 : 0.56) + p.x * (isPhone ? 18 : 42);

      // Peak height scales proportionally to screen height so it never clips on short screens.
      const heightScale = Math.max(0.58, Math.min(1.22, height / 760));
      const liftPulse = 0.88 + Math.sin(tSec * 0.72) * 0.16;

      const projectedRowX = new Float32Array(cols);
      const projectedRowY = new Float32Array(cols);
      const projectedVisible = new Uint8Array(cols);

      for (let r = rows - 1; r >= 0; r--) {
        const zNorm = r / (rows - 1);
        const worldZ = -195 + zNorm * 790;
        const depth = camZ + worldZ;
        if (depth <= 12) continue;

        const scale = fov / depth;
        let lineDrawn = false;
        ctx.beginPath();

        for (let c = 0; c < cols; c++) {
          const xNorm = c / (cols - 1) - 0.5;
          const worldX = xNorm * worldSpanX;

          const diagonalSlope = (xNorm + 0.35) * 90 + (zNorm - 0.15) * 60;
          const peakX = isPortrait ? 0.06 : 0.19;

          const peak1 =
            Math.exp(
              -(
                Math.pow((xNorm - peakX) * 2.45, 2) +
                Math.pow((zNorm - 0.42) * 2.35, 2)
              ),
            ) *
            285 *
            heightScale *
            liftPulse;

          const peak2 =
            Math.exp(
              -(
                Math.pow((xNorm + 0.2) * 3.0, 2) +
                Math.pow((zNorm - 0.68) * 2.8, 2)
              ),
            ) *
            155 *
            heightScale *
            (0.92 + Math.cos(tSec * 0.55) * 0.12);

          const crestWave =
            (Math.sin(xNorm * 6.8 - tSec * 0.9 + zNorm * 3.6) * 30 +
              Math.cos(zNorm * 8.4 - tSec * 0.62 - xNorm * 2.6) * 20) *
            heightScale;

          const elevation =
            peak1 + peak2 + Math.max(0, diagonalSlope * 0.42 * heightScale) + crestWave;
          const worldY = -elevation + 108 * heightScale;

          const sx = centerX + worldX * scale;
          const sy = horizonY + (worldY - camY) * scale;

          projectedRowX[c] = sx;
          projectedRowY[c] = sy;
          const inBounds = sx >= -16 && sx <= width + 16 && sy >= -16 && sy <= height + 16;
          projectedVisible[c] = inBounds ? 1 : 0;

          if (c === 0) ctx.moveTo(sx, sy);
          else ctx.lineTo(sx, sy);
          if (inBounds) lineDrawn = true;
        }

        if (lineDrawn && r % 2 === 0) {
          const ridgeLineAlpha = (isDark ? 0.11 : 0.09) * (1 - zNorm * 0.62);
          ctx.strokeStyle = `rgba(${rgb}, ${ridgeLineAlpha.toFixed(3)})`;
          ctx.lineWidth = isPhone ? 0.6 : 0.75;
          ctx.stroke();
        }

        for (let c = 0; c < cols; c++) {
          if (!projectedVisible[c]) continue;
          const xNorm = c / (cols - 1) - 0.5;
          const sx = projectedRowX[c]!;
          const sy = projectedRowY[c]!;

          const heightFactor = Math.max(
            0,
            Math.min(1, (horizonY + 110 * heightScale - sy) / Math.max(180, height * 0.76)),
          );
          const depthFade = 1 - Math.pow(zNorm, 1.45) * 0.62;
          const edgeFade = Math.max(0.16, 1 - Math.abs(xNorm) * 1.15);

          const alpha = Math.max(
            isDark ? 0.1 : 0.16,
            Math.min(
              isDark ? 0.96 : 0.92,
              ((isDark ? 0.18 : 0.24) + Math.pow(heightFactor, 1.05) * (isDark ? 0.78 : 0.7)) *
                depthFade *
                edgeFade,
            ),
          );
          const baseRadius = isPhone ? 0.75 : 0.95;
          const radius = Math.max(baseRadius, (baseRadius + heightFactor * (isPhone ? 1.5 : 2.15)) * scale * 1.12);

          ctx.fillStyle = `rgba(${rgb}, ${alpha.toFixed(3)})`;
          ctx.beginPath();
          ctx.arc(sx, sy, radius, 0, Math.PI * 2);
          ctx.fill();
        }
      }

      // Soft bottom readability mask tailored for phones vs desktop so hero text stays AAA crisp.
      if (isPortrait) {
        const vGrad = ctx.createLinearGradient(0, height * 0.42, 0, height);
        if (isDark) {
          vGrad.addColorStop(0, "rgba(0, 0, 0, 0)");
          vGrad.addColorStop(0.5, "rgba(0, 0, 0, 0.76)");
          vGrad.addColorStop(1, "rgba(0, 0, 0, 0.96)");
        } else {
          vGrad.addColorStop(0, "rgba(245, 245, 242, 0)");
          vGrad.addColorStop(0.5, "rgba(245, 245, 242, 0.8)");
          vGrad.addColorStop(1, "rgba(245, 245, 242, 0.97)");
        }
        ctx.fillStyle = vGrad;
        ctx.fillRect(0, height * 0.42, width, height * 0.58);
      } else {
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
      }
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
