import React from 'react';
import {AbsoluteFill, useCurrentFrame, useVideoConfig} from 'remotion';
import {clamp, rgba} from './motion';

export type GradientBackgroundProps = {
  primaryColor?: string;
  secondaryColor?: string;
  accentColor?: string;
  backgroundColor?: string;
  intensity?: number;
  speed?: number;
  grid?: boolean;
};

/**
 * Full-bleed animated background. Motion is a pure function of the frame and
 * composition dimensions, so every render of a frame is identical.
 */
export const GradientBackground: React.FC<GradientBackgroundProps> = ({
  primaryColor = '#2563EB',
  secondaryColor = '#7C3AED',
  accentColor = '#22D3EE',
  backgroundColor = '#080A10',
  intensity = 0.9,
  speed = 1,
  grid = true,
}) => {
  const frame = useCurrentFrame();
  const {width, height, fps} = useVideoConfig();
  const t = (frame / Math.max(1, fps)) * clamp(speed, 0, 4);
  const strength = clamp(intensity, 0, 1.5);
  const minSide = Math.min(width, height);

  const blob = (
    color: string,
    x: number,
    y: number,
    size: number,
    phase: number,
  ): React.CSSProperties => ({
    position: 'absolute',
    width: size,
    height: size,
    left: x - size / 2,
    top: y - size / 2,
    borderRadius: '50%',
    background: `radial-gradient(circle at 35% 35%, ${rgba(color, 0.78 * strength)}, ${rgba(color, 0)} 68%)`,
    // A small blur softens the gradient's clipped edge at a fraction of the
    // original 60px filter cost; larger blurs measured ~2x slower in Chromium.
    filter: `blur(${Math.max(6, Math.round(size * 0.022))}px)`,
    transform: `translate3d(${Math.sin(t * 0.55 + phase) * size * 0.08}px, ${Math.cos(t * 0.43 + phase) * size * 0.07}px, 0) scale(${1 + Math.sin(t * 0.31 + phase) * 0.08})`,
  });

  return (
    <AbsoluteFill style={{backgroundColor, overflow: 'hidden'}}>
      <AbsoluteFill
        style={{
          background: `linear-gradient(${135 + Math.sin(t * 0.12) * 10}deg, ${backgroundColor} 0%, ${rgba(primaryColor, 0.16 * strength)} 48%, ${backgroundColor} 100%)`,
        }}
      />
      <div style={blob(primaryColor, width * 0.22, height * 0.25, minSide * 0.95, 0)} />
      <div style={blob(secondaryColor, width * 0.82, height * 0.2, minSide * 0.82, 1.7)} />
      <div style={blob(accentColor, width * 0.68, height * 0.85, minSide * 0.68, 3.1)} />
      {grid ? (
        <AbsoluteFill
          style={{
            opacity: 0.12 * clamp(strength, 0, 1),
            backgroundImage:
              'linear-gradient(rgba(255,255,255,0.32) 1px, transparent 1px), linear-gradient(90deg, rgba(255,255,255,0.32) 1px, transparent 1px)',
            backgroundSize: `${Math.max(24, Math.round(width / 28))}px ${Math.max(24, Math.round(width / 28))}px`,
            backgroundPosition: `0px ${(t * 5) % Math.max(24, Math.round(width / 28))}px`,
          }}
        />
      ) : null}
      <AbsoluteFill
        style={{
          background: `radial-gradient(ellipse at center, transparent 35%, ${rgba(backgroundColor, 0.82)} 100%)`,
        }}
      />
    </AbsoluteFill>
  );
};
