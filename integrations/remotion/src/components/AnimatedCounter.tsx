import React from 'react';
import {AbsoluteFill, useCurrentFrame, useVideoConfig} from 'remotion';
import {clamp, easeOutCubic, entrance, rgba, safePixels} from './motion';

export type AnimatedCounterProps = {
  value?: number;
  prefix?: string;
  suffix?: string;
  label?: string;
  decimals?: number;
  startFrame?: number;
  durationFrames?: number;
  color?: string;
  accentColor?: string;
  textColor?: string;
  backgroundColor?: string;
  fontFamily?: string;
  align?: 'left' | 'center' | 'right';
  thousandsSeparator?: string;
  decimalSeparator?: string;
  safeMarginPct?: number;
  subtitle?: string;
};

const formatNumber = (
  value: number,
  decimals: number,
  thousands: string,
  decimal: string,
): string => {
  const safeDecimals = Math.max(0, Math.min(6, Math.round(decimals)));
  const fixed = Math.abs(value).toFixed(safeDecimals);
  const [whole, fraction] = fixed.split('.');
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, thousands);
  const body = fraction ? `${grouped}${decimal}${fraction}` : grouped;
  return value < 0 ? `-${body}` : body;
};

/** Animated statistic with an editable label, prefix, suffix and precision. */
export const AnimatedCounter: React.FC<AnimatedCounterProps> = ({
  value = 1250000,
  prefix = '',
  suffix = '+',
  label = 'Views',
  decimals = 0,
  startFrame = 0,
  durationFrames = 36,
  color = '#22D3EE',
  accentColor = '#FDE047',
  textColor = '#F8FAFC',
  backgroundColor = 'transparent',
  fontFamily = "'Inter', 'DejaVu Sans', 'Noto Sans', sans-serif",
  align = 'left',
  thousandsSeparator = '.',
  decimalSeparator = ',',
  safeMarginPct = 0.075,
  subtitle = '',
}) => {
  const frame = useCurrentFrame();
  const {width, height, fps} = useVideoConfig();
  const safe = safePixels(width, height, safeMarginPct);
  const enter = entrance(frame, fps, startFrame, 'spring', 18);
  const countProgress = easeOutCubic(clamp((frame - startFrame) / Math.max(1, durationFrames)));
  const current = value * countProgress;
  const minSide = Math.min(width, height);
  const valueSize = Math.max(44, Math.round(minSide * 0.16));
  const labelSize = Math.max(14, Math.round(minSide * 0.034));
  const justify = align === 'left' ? 'flex-start' : align === 'right' ? 'flex-end' : 'center';
  const textAlign = align;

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
        alignItems: justify,
        boxSizing: 'border-box',
      }}
    >
      <div
        style={{
          transform: `translateY(${enter.y}px) scale(${enter.scale})`,
          opacity: enter.opacity,
          textAlign,
          maxWidth: '94%',
        }}
      >
        {label ? (
          <div
            style={{
              fontSize: labelSize,
              fontWeight: 700,
              letterSpacing: labelSize * 0.14,
              textTransform: 'uppercase',
              color: accentColor,
              marginBottom: Math.round(valueSize * 0.12),
            }}
          >
            {label}
          </div>
        ) : null}
        <div
          style={{
            display: 'inline-flex',
            alignItems: 'baseline',
            gap: Math.round(valueSize * 0.06),
            lineHeight: 0.96,
            fontWeight: 850,
            letterSpacing: -valueSize * 0.045,
            fontVariantNumeric: 'tabular-nums',
            textShadow: `0 0 ${Math.round(valueSize * 0.3)}px ${rgba(color, 0.28)}`,
          }}
        >
          {prefix ? (
            <span style={{fontSize: Math.round(valueSize * 0.5), color: accentColor}}>{prefix}</span>
          ) : null}
          <span style={{fontSize: valueSize, color}}>
            {formatNumber(current, decimals, thousandsSeparator, decimalSeparator)}
          </span>
          {suffix ? (
            <span style={{fontSize: Math.round(valueSize * 0.5), color: accentColor}}>{suffix}</span>
          ) : null}
        </div>
        <div
          style={{
            marginTop: Math.round(valueSize * 0.12),
            height: Math.max(4, Math.round(minSide * 0.007)),
            width: `${Math.round(12 + countProgress * 46)}%`,
            minWidth: Math.round(minSide * 0.12),
            marginLeft: align === 'center' ? 'auto' : 0,
            marginRight: align === 'right' ? 'auto' : undefined,
            borderRadius: 999,
            background: `linear-gradient(90deg, ${color}, ${accentColor})`,
          }}
        />
        {subtitle ? (
          <div
            style={{
              marginTop: Math.round(labelSize * 0.7),
              fontSize: Math.max(13, Math.round(labelSize * 0.82)),
              lineHeight: 1.35,
              color: rgba(textColor, 0.76),
              fontWeight: 500,
            }}
          >
            {subtitle}
          </div>
        ) : null}
      </div>
    </AbsoluteFill>
  );
};
