import React from 'react';
import {AbsoluteFill, useCurrentFrame, useVideoConfig} from 'remotion';
import {clamp, easeInOutCubic, rgba} from './motion';

export type SceneTransitionProps = {
  children?: React.ReactNode;
  enterFrames?: number;
  exitFrames?: number;
  mode?: 'fade' | 'slide' | 'wipe' | 'zoom';
  direction?: 'left' | 'right' | 'up' | 'down';
  backgroundColor?: string;
  accentColor?: string;
  style?: React.CSSProperties;
};

/**
 * Frame-based scene wrapper. Place inside <Sequence> to transition a scene
 * without relying on CSS animations or wall-clock timers.
 */
export const SceneTransition: React.FC<SceneTransitionProps> = ({
  children,
  enterFrames = 12,
  exitFrames = 12,
  mode = 'fade',
  direction = 'left',
  accentColor = '#22D3EE',
  style,
}) => {
  const frame = useCurrentFrame();
  const {fps, durationInFrames} = useVideoConfig();
  const enterFramesSafe = Math.max(1, Math.round(enterFrames));
  const exitFramesSafe = Math.max(1, Math.round(exitFrames));
  const enter = easeInOutCubic(clamp(frame / enterFramesSafe));
  const exitProgress = easeInOutCubic(clamp((durationInFrames - 1 - frame) / exitFramesSafe));
  const visibility = Math.min(enter, exitProgress);
  const offset = (1 - visibility) * 8;
  const slide =
    direction === 'left' ? `translateX(${offset}%)` :
    direction === 'right' ? `translateX(${-offset}%)` :
    direction === 'up' ? `translateY(${offset}%)` :
    `translateY(${-offset}%)`;
  const transform = mode === 'slide' ? slide : mode === 'zoom' ? `scale(${0.9 + visibility * 0.1})` : 'none';
  const clipPath = mode === 'wipe'
    ? direction === 'left' || direction === 'right'
      ? `inset(0 ${Math.round((1 - visibility) * 100)}% 0 ${direction === 'right' ? Math.round((1 - visibility) * 100) : 0}%)`
      : `inset(${direction === 'down' ? Math.round((1 - visibility) * 100) : 0}% 0 ${direction === 'up' ? Math.round((1 - visibility) * 100) : 0}% 0)`
    : undefined;

  return (
    <AbsoluteFill
      style={{
        opacity: mode === 'wipe' ? 1 : visibility,
        transform,
        clipPath,
        overflow: 'hidden',
        ...style,
      }}
    >
      {children}
      {mode === 'wipe' && visibility < 1 ? (
        <div
          style={{
            position: 'absolute',
            inset: 0,
            pointerEvents: 'none',
            background: `linear-gradient(90deg, ${rgba(accentColor, 0)}, ${rgba(accentColor, 0.12)})`,
            opacity: 1 - visibility,
          }}
        />
      ) : null}
    </AbsoluteFill>
  );
};
