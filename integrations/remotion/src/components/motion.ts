/**
 * Deterministic frame-based motion helpers shared by the VIDCraft Remotion
 * component collection. No wall-clock time, unseeded randomness or timers.
 */
import {interpolate, spring} from 'remotion';

export type AnimationStyle = 'spring' | 'fade' | 'slide' | 'scale' | 'none';

export const clamp = (value: number, low = 0, high = 1): number =>
  Math.max(low, Math.min(high, value));

export const progress = (
  frame: number,
  start: number,
  duration: number,
): number => {
  if (!Number.isFinite(frame) || !Number.isFinite(start)) return 0;
  const span = Math.max(1, Number.isFinite(duration) ? duration : 1);
  return clamp((frame - start) / span);
};

export const easeOutCubic = (t: number): number => {
  const c = clamp(t);
  return 1 - Math.pow(1 - c, 3);
};

export const easeInOutCubic = (t: number): number => {
  const c = clamp(t);
  return c < 0.5 ? 4 * c * c * c : 1 - Math.pow(-2 * c + 2, 3) / 2;
};

export const entrance = (
  frame: number,
  fps: number,
  start: number,
  style: AnimationStyle,
  durationFrames = 18,
): {value: number; opacity: number; y: number; x: number; scale: number} => {
  const local = frame - start;
  if (style === 'none' || local < 0) {
    const visible = style === 'none' ? 1 : 0;
    return {value: visible, opacity: visible, y: 0, x: 0, scale: 1};
  }
  if (style === 'fade') {
    const value = easeOutCubic(progress(local, 0, durationFrames));
    return {value, opacity: value, y: 0, x: 0, scale: 1};
  }
  if (style === 'slide') {
    const value = easeOutCubic(progress(local, 0, durationFrames));
    return {value, opacity: value, y: (1 - value) * 42, x: 0, scale: 1};
  }
  if (style === 'scale') {
    const value = easeOutCubic(progress(local, 0, durationFrames));
    return {value, opacity: value, y: 0, x: 0, scale: 0.86 + 0.14 * value};
  }
  const value = spring({
    frame: Math.max(0, local),
    fps: Math.max(1, fps),
    config: {damping: 200, stiffness: 120, mass: 0.9},
    durationInFrames: Math.max(1, durationFrames),
  });
  return {
    value: clamp(value, 0, 1.12),
    opacity: clamp(value, 0, 1),
    y: (1 - clamp(value)) * 70,
    x: 0,
    scale: 0.92 + 0.08 * clamp(value),
  };
};

export const exit = (
  frame: number,
  totalFrames: number,
  durationFrames = 14,
): number => {
  const remaining = totalFrames - 1 - frame;
  return easeInOutCubic(progress(remaining, 0, durationFrames));
};

export const rgba = (hex: string, alpha: number): string => {
  const raw = String(hex || '').trim().replace('#', '');
  const full = raw.length === 3
    ? raw.split('').map((c) => c + c).join('')
    : raw;
  if (!/^[0-9a-fA-F]{6}$/.test(full)) return `rgba(37, 99, 235, ${clamp(alpha)})`;
  const n = parseInt(full, 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${clamp(alpha)})`;
};

export const mix = (a: number, b: number, t: number): number =>
  a + (b - a) * clamp(t);

export const safePixels = (
  width: number,
  height: number,
  marginPct: number,
): {x: number; y: number; width: number; height: number} => {
  const m = clamp(marginPct, 0.02, 0.3);
  return {
    x: width * m,
    y: height * m,
    width: width * (1 - 2 * m),
    height: height * (1 - 2 * m),
  };
};

export const interpolateClamped = (
  frame: number,
  input: [number, number],
  output: [number, number],
): number =>
  interpolate(frame, input, output, {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
