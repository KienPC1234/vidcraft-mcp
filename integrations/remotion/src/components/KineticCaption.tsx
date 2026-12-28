import React from 'react';
import {AbsoluteFill, useCurrentFrame, useVideoConfig} from 'remotion';
import {clamp, easeOutCubic, rgba} from './motion';

export type CaptionWord = {
  text: string;
  start_ms: number;
  end_ms: number;
  highlight?: boolean;
};

export type KineticCaptionProps = {
  words?: CaptionWord[];
  textColor?: string;
  activeColor?: string;
  highlightColor?: string;
  backgroundColor?: string;
  accentColor?: string;
  position?: 'top' | 'center' | 'bottom';
  safeAreaBottomPct?: number;
  fontFamily?: string;
  maxWidthPct?: number;
  showProgressBar?: boolean;
  highlightBackground?: boolean;
};

/**
 * Word-timed kinetic captions. Word timing comes from explicit millisecond
 * intervals (e.g. forced alignment) and is converted through the composition
 * frame rate; there is no guessed timing or locale-dependent text logic.
 * Layout leaves a configurable bottom safe area for vertical social formats.
 */
export const KineticCaption: React.FC<KineticCaptionProps> = ({
  words = [],
  textColor = '#F8FAFC',
  activeColor = '#FFFFFF',
  highlightColor = '#FDE047',
  backgroundColor = '#080A10',
  accentColor = '#22D3EE',
  position = 'bottom',
  safeAreaBottomPct = 0.18,
  fontFamily = "'Inter', 'DejaVu Sans', 'Noto Sans', sans-serif",
  maxWidthPct = 0.86,
  showProgressBar = true,
  highlightBackground = true,
}) => {
  const frame = useCurrentFrame();
  const {width, height, fps, durationInFrames} = useVideoConfig();
  const ordered = [...words].sort((a, b) => a.start_ms - b.start_ms);
  const nowMs = (frame / Math.max(1, fps)) * 1000;
  const activeIndex = ordered.findIndex((w) => nowMs >= w.start_ms && nowMs < w.end_ms);
  const first = ordered[0];
  const last = ordered[ordered.length - 1];
  const firstMs = first ? first.start_ms : 0;
  const lastMs = last ? Math.max(firstMs + 1, last.end_ms) : 1;
  const groupSpan = Math.max(1, lastMs - firstMs);
  const groupStart = Math.floor((nowMs - firstMs) / 4200);
  const groupIndex = Math.max(0, groupStart);
  const visible = ordered.filter((w) => {
    const relative = Math.floor((w.start_ms - firstMs) / 4200);
    return relative === groupIndex || (activeIndex >= 0 && w === ordered[activeIndex]);
  });
  const shown = visible.length > 0 ? visible : ordered.slice(0, 8);
  const minSide = Math.min(width, height);
  const fontSize = Math.max(22, Math.round(minSide * (width > height ? 0.052 : 0.062)));
  const pad = Math.round(fontSize * 0.36);
  const topPct = position === 'top' ? 0.14 : position === 'center' ? 0.36 : 0;
  const bottomPct = position === 'bottom' ? safeAreaBottomPct : 0;
  const progress = clamp((nowMs - firstMs) / groupSpan);
  const barProgress = (groupIndex * 4200 + 4200) / groupSpan;

  return (
    <AbsoluteFill
      style={{
        fontFamily,
        pointerEvents: 'none',
        paddingLeft: width * 0.07,
        paddingRight: width * 0.07,
        paddingTop: height * topPct,
        paddingBottom: height * bottomPct,
        display: 'flex',
        flexDirection: 'column',
        justifyContent: position === 'top' ? 'flex-start' : position === 'center' ? 'center' : 'flex-end',
        alignItems: 'center',
        boxSizing: 'border-box',
      }}
    >
      <div
        style={{
          maxWidth: `${Math.round(clamp(maxWidthPct, 0.5, 0.98) * 100)}%`,
          display: 'flex',
          flexWrap: 'wrap',
          justifyContent: 'center',
          alignItems: 'center',
          gap: `${Math.round(fontSize * 0.18)}px ${Math.round(fontSize * 0.28)}px`,
          padding: `${pad}px ${Math.round(pad * 1.25)}px`,
          borderRadius: Math.round(fontSize * 0.42),
          background: rgba(backgroundColor, 0.72),
          border: `1px solid ${rgba(accentColor, 0.26)}`,
          boxShadow: `0 ${Math.round(fontSize * 0.25)}px ${Math.round(fontSize * 0.9)}px ${rgba('#000000', 0.38)}`,
        }}
      >
        {shown.map((word, idx) => {
          const isActive = activeIndex >= 0 && word === ordered[activeIndex];
          const isPast = activeIndex >= 0 && word.end_ms <= nowMs;
          const highlight = Boolean(word.highlight);
          const reveal = easeOutCubic(clamp((nowMs - word.start_ms + 160) / 220));
          const color = isActive
            ? (highlight ? highlightColor : activeColor)
            : isPast
              ? (highlight ? highlightColor : textColor)
              : rgba(textColor, 0.72);
          return (
            <span
              key={`${word.start_ms}-${idx}-${word.text}`}
              style={{
                display: 'inline-block',
                fontSize,
                lineHeight: 1.12,
                fontWeight: isActive || highlight ? 800 : 650,
                color,
                opacity: reveal,
                transform: `translateY(${(1 - reveal) * fontSize * 0.18}px) scale(${isActive ? 1.06 : 1})`,
                textShadow: isActive ? `0 0 ${Math.round(fontSize * 0.32)}px ${rgba(accentColor, 0.45)}` : 'none',
                padding: highlight && highlightBackground ? `0 ${Math.round(fontSize * 0.12)}px` : 0,
                borderRadius: Math.round(fontSize * 0.16),
                backgroundColor: highlight && highlightBackground ? rgba(highlightColor, 0.14) : 'transparent',
              }}
            >
              {word.text}
            </span>
          );
        })}
      </div>
      {showProgressBar ? (
        <div
          style={{
            width: `${Math.round(clamp(maxWidthPct, 0.5, 0.98) * 100)}%`,
            height: Math.max(3, Math.round(fontSize * 0.055)),
            marginTop: Math.round(fontSize * 0.34),
            borderRadius: 999,
            background: rgba(textColor, 0.18),
            overflow: 'hidden',
          }}
        >
          <div
            style={{
              height: '100%',
              width: `${Math.round(clamp(Math.max(progress, barProgress - 0.2), 0, 1) * 100)}%`,
              background: `linear-gradient(90deg, ${accentColor}, ${highlightColor})`,
              borderRadius: 999,
            }}
          />
        </div>
      ) : null}
    </AbsoluteFill>
  );
};
