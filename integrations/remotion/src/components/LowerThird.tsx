import React from 'react';
import {AbsoluteFill, useCurrentFrame, useVideoConfig} from 'remotion';
import {clamp, easeOutCubic, entrance, exit, rgba, safePixels} from './motion';

export type LowerThirdProps = {
  name?: string;
  role?: string;
  accentColor?: string;
  primaryColor?: string;
  textColor?: string;
  backgroundColor?: string;
  fontFamily?: string;
  delayFrames?: number;
  align?: 'left' | 'right';
  safeMarginPct?: number;
  showMonogram?: boolean;
};

/** Animated broadcast-style lower third for interviews, explainers and ads. */
export const LowerThird: React.FC<LowerThirdProps> = ({
  name = 'Nguyễn Minh Anh',
  role = 'Creative Director',
  accentColor = '#22D3EE',
  primaryColor = '#2563EB',
  textColor = '#F8FAFC',
  backgroundColor = '#0B1220',
  fontFamily = "'Inter', 'DejaVu Sans', 'Noto Sans', sans-serif",
  delayFrames = 0,
  align = 'left',
  safeMarginPct = 0.065,
  showMonogram = true,
}) => {
  const frame = useCurrentFrame();
  const {width, height, fps, durationInFrames} = useVideoConfig();
  const safe = safePixels(width, height, safeMarginPct);
  const enter = entrance(frame, fps, delayFrames, 'spring', 18);
  const textEnter = entrance(frame, fps, delayFrames + 5, 'slide', 16);
  const line = easeOutCubic(clamp((frame - delayFrames) / 18));
  const out = exit(frame, durationInFrames, 12);
  const minSide = Math.min(width, height);
  const nameSize = Math.max(20, Math.round(minSide * 0.052));
  const roleSize = Math.max(13, Math.round(minSide * 0.028));
  const monogram = Math.round(nameSize * 1.9);
  const initial = (name.trim().charAt(0) || 'V').toUpperCase();
  const isRight = align === 'right';

  return (
    <AbsoluteFill
      style={{
        fontFamily,
        paddingLeft: safe.x,
        paddingRight: safe.x,
        paddingBottom: safe.y,
        display: 'flex',
        flexDirection: 'column',
        alignItems: isRight ? 'flex-end' : 'flex-start',
        justifyContent: 'flex-end',
        boxSizing: 'border-box',
        opacity: out,
      }}
    >
      <div
        style={{
          display: 'flex',
          alignItems: 'stretch',
          gap: Math.round(nameSize * 0.55),
          maxWidth: '92%',
          padding: `${Math.round(nameSize * 0.5)}px ${Math.round(nameSize * 0.8)}px`,
          borderRadius: Math.round(nameSize * 0.42),
          background: rgba(backgroundColor, 0.9),
          border: `1px solid ${rgba(accentColor, 0.32)}`,
          boxShadow: `0 ${Math.round(nameSize * 0.3)}px ${Math.round(nameSize * 1.2)}px ${rgba('#000000', 0.4)}`,
          transform: `translateY(${enter.y * 0.55}px)`,
          opacity: enter.opacity,
        }}
      >
        <div
          style={{
            width: Math.max(4, Math.round(nameSize * 0.09)),
            borderRadius: 999,
            background: `linear-gradient(180deg, ${accentColor}, ${primaryColor})`,
            transformOrigin: isRight ? 'bottom' : 'bottom',
            transform: `scaleY(${line})`,
          }}
        />
        {showMonogram ? (
          <div
            style={{
              width: monogram,
              height: monogram,
              flex: '0 0 auto',
              borderRadius: '50%',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              background: `linear-gradient(135deg, ${primaryColor}, ${accentColor})`,
              color: '#FFFFFF',
              fontWeight: 800,
              fontSize: Math.round(monogram * 0.42),
              boxShadow: `0 0 ${Math.round(monogram * 0.22)}px ${rgba(accentColor, 0.35)}`,
            }}
          >
            {initial}
          </div>
        ) : null}
        <div
          style={{
            display: 'flex',
            flexDirection: 'column',
            justifyContent: 'center',
            transform: `translateX(${(1 - textEnter.value) * (isRight ? 24 : -24)}px)`,
            opacity: textEnter.opacity,
            minWidth: 0,
          }}
        >
          <div
            style={{
              color: textColor,
              fontSize: nameSize,
              lineHeight: 1.1,
              fontWeight: 800,
              letterSpacing: -nameSize * 0.02,
              whiteSpace: 'nowrap',
              overflow: 'hidden',
              textOverflow: 'ellipsis',
            }}
          >
            {name}
          </div>
          <div
            style={{
              marginTop: Math.round(roleSize * 0.38),
              color: accentColor,
              fontSize: roleSize,
              lineHeight: 1.25,
              fontWeight: 650,
              letterSpacing: roleSize * 0.06,
              textTransform: 'uppercase',
              whiteSpace: 'nowrap',
              overflow: 'hidden',
              textOverflow: 'ellipsis',
            }}
          >
            {role}
          </div>
        </div>
      </div>
    </AbsoluteFill>
  );
};
