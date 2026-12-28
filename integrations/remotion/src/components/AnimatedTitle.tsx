import React from 'react';
import {AbsoluteFill, useCurrentFrame, useVideoConfig} from 'remotion';
import {AnimationStyle, clamp, easeOutCubic, entrance, exit, rgba, safePixels} from './motion';

export type AnimatedTitleProps = {
  title?: string;
  subtitle?: string;
  eyebrow?: string;
  primaryColor?: string;
  accentColor?: string;
  backgroundColor?: string;
  textColor?: string;
  mutedColor?: string;
  animationStyle?: AnimationStyle;
  align?: 'left' | 'center' | 'right';
  fontFamily?: string;
  safeMarginPct?: number;
  titleScale?: number;
  delayFrames?: number;
  showAccentLine?: boolean;
};

/**
 * Hierarchical title card with an optional eyebrow, accent line and subtitle.
 * Sizes derive from the composition height so the same props work at 360p,
 * 1080p and vertical canvases.
 */
export const AnimatedTitle: React.FC<AnimatedTitleProps> = ({
  title = 'Introducing VidCraft',
  subtitle = 'Create with AI',
  eyebrow = '',
  primaryColor = '#2563EB',
  accentColor = '#22D3EE',
  backgroundColor = 'transparent',
  textColor = '#F8FAFC',
  mutedColor = '#CBD5E1',
  animationStyle = 'spring',
  align = 'left',
  fontFamily = "'Inter', 'DejaVu Sans', 'Noto Sans', sans-serif",
  safeMarginPct = 0.075,
  titleScale = 1,
  delayFrames = 0,
  showAccentLine = true,
}) => {
  const frame = useCurrentFrame();
  const {width, height, fps, durationInFrames} = useVideoConfig();
  const safe = safePixels(width, height, safeMarginPct);
  const enter = entrance(frame, fps, delayFrames, animationStyle, 20);
  const subEnter = entrance(frame, fps, delayFrames + 8, animationStyle, 20);
  const lineProgress = easeOutCubic(clamp((frame - delayFrames - 4) / 22));
  const out = exit(frame, durationInFrames, 14);
  const minSide = Math.min(width, height);
  const titleSize = Math.max(28, Math.round(height * 0.095 * titleScale));
  const subtitleSize = Math.max(16, Math.round(height * 0.034 * titleScale));
  const eyebrowSize = Math.max(12, Math.round(height * 0.022 * titleScale));
  const justify = align === 'left' ? 'flex-start' : align === 'right' ? 'flex-end' : 'center';
  const textAlign = align;

  return (
    <AbsoluteFill
      style={{
        backgroundColor,
        color: textColor,
        fontFamily,
        paddingLeft: safe.x,
        paddingRight: safe.x,
        paddingTop: safe.y,
        paddingBottom: safe.y,
        display: 'flex',
        flexDirection: 'column',
        justifyContent: 'center',
        alignItems: justify,
        opacity: out,
        boxSizing: 'border-box',
      }}
    >
      <div
        style={{
          maxWidth: '92%',
          textAlign,
          transform: `translateY(${enter.y}px) scale(${enter.scale})`,
          opacity: enter.opacity,
        }}
      >
        {eyebrow ? (
          <div
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: Math.round(minSide * 0.012),
              padding: `${Math.round(eyebrowSize * 0.42)}px ${Math.round(eyebrowSize * 0.85)}px`,
              marginBottom: Math.round(height * 0.024),
              borderRadius: 999,
              border: `1px solid ${rgba(accentColor, 0.45)}`,
              background: rgba(primaryColor, 0.18),
              color: accentColor,
              fontSize: eyebrowSize,
              fontWeight: 700,
              letterSpacing: eyebrowSize * 0.12,
              textTransform: 'uppercase',
            }}
          >
            <span
              style={{
                width: Math.round(eyebrowSize * 0.42),
                height: Math.round(eyebrowSize * 0.42),
                borderRadius: '50%',
                background: accentColor,
                boxShadow: `0 0 ${Math.round(eyebrowSize * 0.8)}px ${accentColor}`,
              }}
            />
            {eyebrow}
          </div>
        ) : null}
        <div
          style={{
            fontSize: titleSize,
            lineHeight: 1.04,
            fontWeight: 800,
            letterSpacing: -titleSize * 0.035,
            textShadow: `0 ${Math.round(titleSize * 0.06)}px ${Math.round(titleSize * 0.28)}px ${rgba(backgroundColor === 'transparent' ? '#000000' : backgroundColor, 0.45)}`,
          }}
        >
          {title}
        </div>
        {showAccentLine ? (
          <div
            style={{
              height: Math.max(4, Math.round(height * 0.006)),
              width: `${Math.round(lineProgress * 38)}%`,
              minWidth: Math.round(minSide * 0.08),
              marginTop: Math.round(height * 0.028),
              marginBottom: Math.round(height * 0.024),
              marginLeft: align === 'center' ? 'auto' : 0,
              marginRight: align === 'right' ? 'auto' : undefined,
              borderRadius: 999,
              background: `linear-gradient(90deg, ${primaryColor}, ${accentColor})`,
              boxShadow: `0 0 ${Math.round(minSide * 0.025)}px ${rgba(accentColor, 0.45)}`,
            }}
          />
        ) : null}
        {subtitle ? (
          <div
            style={{
              fontSize: subtitleSize,
              lineHeight: 1.35,
              color: mutedColor,
              fontWeight: 500,
              maxWidth: '86%',
              marginLeft: align === 'center' ? 'auto' : 0,
              marginRight: align === 'right' ? 'auto' : undefined,
              transform: `translateY(${subEnter.y * 0.6}px)`,
              opacity: subEnter.opacity,
            }}
          >
            {subtitle}
          </div>
        ) : null}
      </div>
    </AbsoluteFill>
  );
};
