import React from 'react';
import {AbsoluteFill, Img, useCurrentFrame, useVideoConfig} from 'remotion';
import {clamp, easeOutCubic, entrance, rgba, safePixels} from './motion';

export type ImageRevealProps = {
  imageSrc?: string;
  alt?: string;
  caption?: string;
  eyebrow?: string;
  primaryColor?: string;
  accentColor?: string;
  backgroundColor?: string;
  textColor?: string;
  revealDirection?: 'left' | 'right' | 'up' | 'down' | 'circle' | 'fade';
  startFrame?: number;
  durationFrames?: number;
  kenBurns?: boolean;
  showFrame?: boolean;
  fontFamily?: string;
  safeMarginPct?: number;
  imageFit?: 'cover' | 'contain';
};

/**
 * Deterministic image reveal. `imageSrc` should be a data URI or a URL that
 * the operator explicitly allows in the runtime; nothing is fetched by default.
 */
export const ImageReveal: React.FC<ImageRevealProps> = ({
  imageSrc = '',
  alt = 'VIDCraft composition image',
  caption = '',
  eyebrow = '',
  primaryColor = '#2563EB',
  accentColor = '#22D3EE',
  backgroundColor = '#080A10',
  textColor = '#F8FAFC',
  revealDirection = 'left',
  startFrame = 0,
  durationFrames = 30,
  kenBurns = true,
  showFrame = true,
  fontFamily = "'Inter', 'DejaVu Sans', 'Noto Sans', sans-serif",
  safeMarginPct = 0.07,
  imageFit = 'cover',
}) => {
  const frame = useCurrentFrame();
  const {width, height, fps} = useVideoConfig();
  const safe = safePixels(width, height, safeMarginPct);
  const enter = entrance(frame, fps, startFrame, 'fade', 14);
  const reveal = easeOutCubic(clamp((frame - startFrame) / Math.max(1, durationFrames)));
  const float = kenBurns ? 1 + (frame / Math.max(1, fps)) * 0.035 : 1;
  const minSide = Math.min(width, height);
  const captionSize = Math.max(14, Math.round(minSide * 0.032));
  const eyebrowSize = Math.max(11, Math.round(minSide * 0.022));
  const radius = Math.round(minSide * 0.045);
  const clip =
    revealDirection === 'left' ? `inset(0 ${Math.round((1 - reveal) * 100)}% 0 0 round ${radius}px)` :
    revealDirection === 'right' ? `inset(0 0 0 ${Math.round((1 - reveal) * 100)}% round ${radius}px)` :
    revealDirection === 'up' ? `inset(${Math.round((1 - reveal) * 100)}% 0 0 0 round ${radius}px)` :
    revealDirection === 'down' ? `inset(0 0 ${Math.round((1 - reveal) * 100)}% 0 round ${radius}px)` :
    revealDirection === 'circle' ? `circle(${Math.round(reveal * 78)}% at 50% 50%)` :
    'none';

  return (
    <AbsoluteFill
      style={{
        backgroundColor,
        color: textColor,
        fontFamily,
        padding: safe.y,
        display: 'flex',
        flexDirection: 'column',
        justifyContent: 'center',
        boxSizing: 'border-box',
        opacity: enter.opacity,
      }}
    >
      <div
        style={{
          position: 'relative',
          width: '100%',
          height: '76%',
          borderRadius: radius,
          overflow: 'hidden',
          clipPath: clip,
          background: `linear-gradient(135deg, ${rgba(primaryColor, 0.38)}, ${rgba(accentColor, 0.22)})`,
          border: showFrame ? `2px solid ${rgba(accentColor, 0.42)}` : 'none',
          boxShadow: `0 ${Math.round(minSide * 0.04)}px ${Math.round(minSide * 0.12)}px ${rgba('#000000', 0.45)}`,
          transform: `translateY(${enter.y * 0.4}px) scale(${0.965 + reveal * 0.035})`,
        }}
      >
        {imageSrc ? (
          <Img
            src={imageSrc}
            alt={alt}
            style={{
              width: '100%',
              height: '100%',
              objectFit: imageFit,
              transform: `scale(${float})`,
              transformOrigin: 'center',
            }}
          />
        ) : (
          <div
            style={{
              width: '100%',
              height: '100%',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              background:
                `radial-gradient(circle at ${30 + Math.sin(frame / 20) * 8}% 35%, ${rgba(accentColor, 0.5)}, transparent 42%), ` +
                `linear-gradient(135deg, ${primaryColor}, ${backgroundColor} 78%)`,
            }}
          >
            <div
              style={{
                width: '26%',
                aspectRatio: '1 / 1',
                borderRadius: '50%',
                border: `${Math.max(2, Math.round(minSide * 0.008))}px solid ${rgba('#FFFFFF', 0.65)}`,
                boxShadow: `0 0 ${Math.round(minSide * 0.08)}px ${rgba(accentColor, 0.55)}`,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                fontSize: Math.round(minSide * 0.08),
                fontWeight: 800,
                letterSpacing: -minSide * 0.004,
                color: '#FFFFFF',
              }}
            >
              VC
            </div>
          </div>
        )}
        <div
          style={{
            position: 'absolute',
            inset: 0,
            background: `linear-gradient(180deg, transparent 48%, ${rgba(backgroundColor, 0.82)} 100%)`,
          }}
        />
        {eyebrow ? (
          <div
            style={{
              position: 'absolute',
              left: '5%',
              top: '5%',
              padding: `${Math.round(eyebrowSize * 0.45)}px ${Math.round(eyebrowSize * 0.9)}px`,
              borderRadius: 999,
              background: rgba(backgroundColor, 0.72),
              border: `1px solid ${rgba(accentColor, 0.45)}`,
              color: accentColor,
              fontSize: eyebrowSize,
              fontWeight: 800,
              letterSpacing: eyebrowSize * 0.14,
              textTransform: 'uppercase',
            }}
          >
            {eyebrow}
          </div>
        ) : null}
        {caption ? (
          <div
            style={{
              position: 'absolute',
              left: '5%',
              right: '5%',
              bottom: '5%',
              fontSize: captionSize,
              lineHeight: 1.25,
              fontWeight: 700,
              color: textColor,
              transform: `translateY(${(1 - reveal) * captionSize * 0.6}px)`,
              opacity: reveal,
            }}
          >
            {caption}
          </div>
        ) : null}
      </div>
    </AbsoluteFill>
  );
};
