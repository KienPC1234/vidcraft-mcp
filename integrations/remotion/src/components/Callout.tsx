import React from 'react';
import {AbsoluteFill, useCurrentFrame, useVideoConfig} from 'remotion';
import {clamp, entrance, exit, rgba, safePixels} from './motion';

export type CalloutProps = {
  label?: string;
  text?: string;
  color?: string;
  textColor?: string;
  backgroundColor?: string;
  position?: 'left' | 'right' | 'top-left' | 'top-right' | 'bottom-left' | 'bottom-right';
  delayFrames?: number;
  pointer?: boolean;
  fontFamily?: string;
  safeMarginPct?: number;
  pulse?: boolean;
};

/** Small annotation card with optional pulsing pointer ring. */
export const Callout: React.FC<CalloutProps> = ({
  label = 'New',
  text = 'Editable composition',
  color = '#FDE047',
  textColor = '#F8FAFC',
  backgroundColor = '#0B1220',
  position = 'right',
  delayFrames = 0,
  pointer = true,
  fontFamily = "'Inter', 'DejaVu Sans', 'Noto Sans', sans-serif",
  safeMarginPct = 0.065,
  pulse = true,
}) => {
  const frame = useCurrentFrame();
  const {width, height, fps, durationInFrames} = useVideoConfig();
  const safe = safePixels(width, height, safeMarginPct);
  const enter = entrance(frame, fps, delayFrames, 'spring', 18);
  const out = exit(frame, durationInFrames, 12);
  const minSide = Math.min(width, height);
  const textSize = Math.max(15, Math.round(minSide * 0.035));
  const labelSize = Math.max(11, Math.round(minSide * 0.022));
  const pulseScale = pulse ? 1 + Math.sin((frame / Math.max(1, fps)) * Math.PI * 2.2) * 0.12 : 1;
  const pulseOpacity = pulse ? 0.45 + Math.sin((frame / Math.max(1, fps)) * Math.PI * 2.2) * 0.2 : 0.35;
  const isRight = position.includes('right');
  // Plain left/right callouts sit in the upper third, leaving the lower third
  // clear for captions and lower thirds.
  const isTop = !position.includes('bottom');

  return (
    <AbsoluteFill
      style={{
        fontFamily,
        padding: safe.y,
        display: 'flex',
        flexDirection: 'column',
        alignItems: isRight ? 'flex-end' : 'flex-start',
        justifyContent: isTop ? 'flex-start' : 'flex-end',
        boxSizing: 'border-box',
        opacity: out,
      }}
      // For plain 'left' / 'right' positions, place the callout in the upper
      // third, leaving the lower third clear for captions and lower thirds.
    >
      <div
        style={{
          display: 'flex',
          flexDirection: isRight ? 'row-reverse' : 'row',
          alignItems: 'center',
          gap: Math.round(textSize * 0.55),
          maxWidth: '82%',
          transform: `translateY(${isTop ? -enter.y * 0.5 : enter.y * 0.5}px) scale(${enter.scale})`,
          opacity: enter.opacity,
        }}
      >
        {pointer ? (
          <div
            style={{
              width: Math.round(textSize * 1.3),
              height: Math.round(textSize * 1.3),
              flex: '0 0 auto',
              borderRadius: '50%',
              border: `2px solid ${color}`,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              transform: `scale(${pulseScale})`,
              boxShadow: `0 0 0 ${Math.round(textSize * 0.18)}px ${rgba(color, pulseOpacity * 0.35)}`,
            }}
          >
            <div
              style={{
                width: '38%',
                height: '38%',
                borderRadius: '50%',
                background: color,
              }}
            />
          </div>
        ) : null}
        <div
          style={{
            padding: `${Math.round(textSize * 0.48)}px ${Math.round(textSize * 0.72)}px`,
            borderRadius: Math.round(textSize * 0.42),
            background: rgba(backgroundColor, 0.92),
            border: `1px solid ${rgba(color, 0.48)}`,
            boxShadow: `0 ${Math.round(textSize * 0.3)}px ${Math.round(textSize * 0.9)}px ${rgba('#000000', 0.38)}`,
          }}
        >
          {label ? (
            <div
              style={{
                fontSize: labelSize,
                fontWeight: 800,
                letterSpacing: labelSize * 0.14,
                textTransform: 'uppercase',
                color,
                marginBottom: Math.round(labelSize * 0.35),
              }}
            >
              {label}
            </div>
          ) : null}
          <div
            style={{
              fontSize: textSize,
              lineHeight: 1.25,
              fontWeight: 650,
              color: textColor,
            }}
          >
            {text}
          </div>
        </div>
      </div>
    </AbsoluteFill>
  );
};
