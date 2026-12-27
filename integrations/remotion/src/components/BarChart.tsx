import React from 'react';
import {AbsoluteFill, useCurrentFrame, useVideoConfig} from 'remotion';
import {clamp, easeOutCubic, entrance, rgba, safePixels} from './motion';

export type BarDatum = {
  label: string;
  value: number;
  color?: string;
};

export type BarChartProps = {
  title?: string;
  subtitle?: string;
  data?: BarDatum[];
  primaryColor?: string;
  accentColor?: string;
  textColor?: string;
  backgroundColor?: string;
  mutedColor?: string;
  maxValue?: number;
  startFrame?: number;
  staggerFrames?: number;
  durationFrames?: number;
  showValues?: boolean;
  unit?: string;
  highlightIndex?: number;
  fontFamily?: string;
  safeMarginPct?: number;
};

/** Animated vertical bar chart with deterministic stagger and value labels. */
export const BarChart: React.FC<BarChartProps> = ({
  title = 'Growth by quarter',
  subtitle = '',
  data = [
    {label: 'Q1', value: 32},
    {label: 'Q2', value: 48},
    {label: 'Q3', value: 61},
    {label: 'Q4', value: 84},
  ],
  primaryColor = '#2563EB',
  accentColor = '#22D3EE',
  textColor = '#F8FAFC',
  backgroundColor = '#080A10',
  mutedColor = '#94A3B8',
  maxValue,
  startFrame = 0,
  staggerFrames = 5,
  durationFrames = 28,
  showValues = true,
  unit = '',
  highlightIndex = -1,
  fontFamily = "'Inter', 'DejaVu Sans', 'Noto Sans', sans-serif",
  safeMarginPct = 0.075,
}) => {
  const frame = useCurrentFrame();
  const {width, height, fps} = useVideoConfig();
  const safe = safePixels(width, height, safeMarginPct);
  const enter = entrance(frame, fps, startFrame, 'fade', 16);
  const minSide = Math.min(width, height);
  const titleSize = Math.max(20, Math.round(minSide * 0.052));
  const labelSize = Math.max(12, Math.round(minSide * 0.027));
  const valueSize = Math.max(13, Math.round(minSide * 0.031));
  const values = data.map((d) => Math.max(0, Number(d.value) || 0));
  const ceiling = maxValue && maxValue > 0
    ? maxValue
    : Math.max(1, ...values) * 1.12;
  const chartHeight = Math.max(80, Math.round(height * 0.46));
  const barGap = Math.round(minSide * 0.028);
  const chartWidth = Math.max(120, safe.width);
  const barWidth = Math.max(16, (chartWidth - barGap * Math.max(0, data.length - 1)) / Math.max(1, data.length));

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
        justifyContent: 'space-between',
        boxSizing: 'border-box',
        opacity: enter.opacity,
      }}
    >
      <div style={{transform: `translateY(${enter.y}px)`}}>
        {title ? (
          <div
            style={{
              fontSize: titleSize,
              fontWeight: 800,
              letterSpacing: -titleSize * 0.03,
              lineHeight: 1.08,
            }}
          >
            {title}
          </div>
        ) : null}
        {subtitle ? (
          <div
            style={{
              marginTop: Math.round(titleSize * 0.25),
              fontSize: labelSize,
              lineHeight: 1.35,
              color: mutedColor,
              fontWeight: 500,
            }}
          >
            {subtitle}
          </div>
        ) : null}
      </div>

      <div
        style={{
          position: 'relative',
          height: chartHeight + Math.round(labelSize * 3.2),
          display: 'flex',
          alignItems: 'flex-end',
          gap: barGap,
          paddingTop: valueSize,
          borderBottom: `1px solid ${rgba(textColor, 0.28)}`,
        }}
      >
        {[0.25, 0.5, 0.75, 1].map((fraction) => (
          <div
            key={fraction}
            style={{
              position: 'absolute',
              left: 0,
              right: 0,
              bottom: Math.round(labelSize * 2.4 + chartHeight * fraction),
              height: 1,
              background: rgba(textColor, 0.09),
            }}
          />
        ))}
        {data.map((datum, idx) => {
          const raw = Math.max(0, Number(datum.value) || 0);
          const delay = startFrame + idx * Math.max(0, staggerFrames);
          const grow = easeOutCubic(clamp((frame - delay) / Math.max(1, durationFrames)));
          const barHeight = Math.max(2, (raw / ceiling) * chartHeight * grow);
          const highlighted = idx === highlightIndex;
          const top = datum.color || (highlighted ? accentColor : primaryColor);
          return (
            <div
              key={`${datum.label}-${idx}`}
              style={{
                flex: '1 1 0',
                minWidth: 0,
                maxWidth: barWidth,
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                justifyContent: 'flex-end',
                height: '100%',
                position: 'relative',
              }}
            >
              <div
                style={{
                  height: barHeight,
                  width: '100%',
                  borderRadius: `${Math.round(barWidth * 0.18)}px ${Math.round(barWidth * 0.18)}px 4px 4px`,
                  background: `linear-gradient(180deg, ${top}, ${rgba(top, highlighted ? 0.82 : 0.45)})`,
                  boxShadow: highlighted ? `0 0 ${Math.round(minSide * 0.04)}px ${rgba(accentColor, 0.42)}` : 'none',
                  opacity: 0.94,
                  position: 'relative',
                }}
              >
                {showValues ? (
                  <div
                    style={{
                      position: 'absolute',
                      left: '-30%',
                      right: '-30%',
                      bottom: `calc(100% + ${Math.round(valueSize * 0.28)}px)`,
                      textAlign: 'center',
                      fontSize: valueSize,
                      fontWeight: 800,
                      color: highlighted ? accentColor : textColor,
                      fontVariantNumeric: 'tabular-nums',
                      opacity: grow,
                    }}
                  >
                    {Math.round(raw * grow)}{unit}
                  </div>
                ) : null}
              </div>
              <div
                style={{
                  position: 'absolute',
                  bottom: -Math.round(labelSize * 2.1),
                  left: '-15%',
                  right: '-15%',
                  textAlign: 'center',
                  fontSize: labelSize,
                  fontWeight: 600,
                  color: highlighted ? accentColor : mutedColor,
                  whiteSpace: 'nowrap',
                  overflow: 'hidden',
                  textOverflow: 'ellipsis',
                }}
              >
                {datum.label}
              </div>
            </div>
          );
        })}
      </div>
    </AbsoluteFill>
  );
};
