import React from 'react';
import {AbsoluteFill, useCurrentFrame, useVideoConfig} from 'remotion';
import {GradientBackground} from './GradientBackground';
import {clamp, easeOutCubic, entrance, exit, rgba, safePixels} from './motion';

export type ProductRevealProps = {
  brand?: string;
  title?: string;
  subtitle?: string;
  price?: string;
  badge?: string;
  primaryColor?: string;
  accentColor?: string;
  backgroundColor?: string;
  textColor?: string;
  animationStyle?: 'spring' | 'fade' | 'slide';
  showPrice?: boolean;
  showBadge?: boolean;
  fontFamily?: string;
  productLabel?: string;
  safeMarginPct?: number;
};

/**
 * Cinematic product reveal built from deterministic transforms, light sweep
 * and a CSS/SVG product stage. No external footage or images are required,
 * so it runs identically offline at any resolution.
 */
export const ProductReveal: React.FC<ProductRevealProps> = ({
  brand = 'VIDCRAFT',
  title = 'Create with AI',
  subtitle = 'From brief to finished film, with editable scenes and frame-accurate export.',
  price = '',
  badge = 'NEW',
  primaryColor = '#2563EB',
  accentColor = '#22D3EE',
  backgroundColor = '#080A10',
  textColor = '#F8FAFC',
  animationStyle = 'spring',
  showPrice = true,
  showBadge = true,
  fontFamily = "'Inter', 'DejaVu Sans', 'Noto Sans', sans-serif",
  productLabel = 'VC',
  safeMarginPct = 0.06,
}) => {
  const frame = useCurrentFrame();
  const {width, height, fps, durationInFrames} = useVideoConfig();
  const safe = safePixels(width, height, safeMarginPct);
  const minSide = Math.min(width, height);
  const portrait = height > width;
  const enter = entrance(frame, fps, 0, animationStyle, 24);
  const copyEnter = entrance(frame, fps, 8, animationStyle === 'fade' ? 'fade' : 'slide', 22);
  const badgeEnter = entrance(frame, fps, 18, 'spring', 16);
  const out = exit(frame, durationInFrames, 14);
  const t = frame / Math.max(1, fps);
  const float = Math.sin(t * 1.35) * minSide * 0.012;
  const rotateY = -16 + Math.sin(t * 0.72) * 11 + (1 - easeOutCubic(clamp(frame / 36))) * 22;
  const rotateX = 7 + Math.cos(t * 0.58) * 4;
  const sweep = ((t * 0.3) % 1.4) - 0.2;
  const stageSize = Math.round(minSide * (portrait ? 0.52 : 0.4));
  const titleSize = Math.max(28, Math.round(minSide * (portrait ? 0.082 : 0.076)));
  const subSize = Math.max(14, Math.round(minSide * 0.029));
  const brandSize = Math.max(12, Math.round(minSide * 0.022));
  const priceSize = Math.max(22, Math.round(minSide * 0.05));

  const stage = (
    <div
      style={{
        width: stageSize,
        height: stageSize,
        position: 'relative',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        perspective: stageSize * 2.4,
      }}
    >
      <div
        style={{
          position: 'absolute',
          inset: '9%',
          borderRadius: '50%',
          border: `1px solid ${rgba(accentColor, 0.34)}`,
          transform: `rotateX(${68 + Math.sin(t * 0.5) * 5}deg) rotateZ(${t * 16}deg)`,
          boxShadow: `0 0 ${Math.round(stageSize * 0.09)}px ${rgba(primaryColor, 0.3)}`,
        }}
      />
      <div
        style={{
          position: 'absolute',
          width: '78%',
          height: '78%',
          borderRadius: '50%',
          background: `radial-gradient(circle at 38% 30%, ${rgba(accentColor, 0.55)}, ${rgba(primaryColor, 0.22)} 48%, transparent 72%)`,
        }}
      />
      <div
        style={{
          width: '58%',
          height: '76%',
          borderRadius: '18%',
          position: 'relative',
          transformStyle: 'preserve-3d',
          transform: `translateY(${float}px) rotateY(${rotateY}deg) rotateX(${rotateX}deg) scale(${enter.scale})`,
          background: `linear-gradient(145deg, #F8FAFC 0%, #CBD5E1 38%, #64748B 100%)`,
          boxShadow: `inset 0 0 ${Math.round(stageSize * 0.04)}px ${rgba('#FFFFFF', 0.8)}, 0 ${Math.round(stageSize * 0.08)}px ${Math.round(stageSize * 0.14)}px ${rgba('#000000', 0.58)}`,
          border: `1px solid ${rgba('#FFFFFF', 0.65)}`,
          overflow: 'hidden',
        }}
      >
        <div
          style={{
            position: 'absolute',
            inset: '7%',
            borderRadius: '13%',
            background: `linear-gradient(160deg, ${backgroundColor}, ${primaryColor} 130%)`,
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            justifyContent: 'center',
            gap: Math.round(stageSize * 0.03),
          }}
        >
          <div
            style={{
              width: '42%',
              aspectRatio: '1 / 1',
              borderRadius: '28%',
              background: `linear-gradient(135deg, ${accentColor}, ${primaryColor})`,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              color: '#FFFFFF',
              fontWeight: 900,
              fontSize: Math.round(stageSize * 0.11),
              letterSpacing: -stageSize * 0.004,
              boxShadow: `0 0 ${Math.round(stageSize * 0.08)}px ${rgba(accentColor, 0.5)}`,
            }}
          >
            {productLabel}
          </div>
          <div
            style={{
              width: '48%',
              height: Math.max(4, Math.round(stageSize * 0.012)),
              borderRadius: 999,
              background: rgba(accentColor, 0.72),
            }}
          />
        </div>
        <div
          style={{
            position: 'absolute',
            top: '-20%',
            bottom: '-20%',
            left: `${sweep * 100}%`,
            width: '18%',
            background: `linear-gradient(90deg, transparent, ${rgba('#FFFFFF', 0.5)}, transparent)`,
            transform: 'rotate(16deg)',
          }}
        />
      </div>
    </div>
  );

  const copy = (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: portrait ? 'center' : 'flex-start',
        textAlign: portrait ? 'center' : 'left',
        maxWidth: portrait ? '94%' : '52%',
        transform: `translateY(${copyEnter.y * 0.55}px)`,
        opacity: copyEnter.opacity,
      }}
    >
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: Math.round(brandSize * 0.55),
          color: accentColor,
          fontSize: brandSize,
          fontWeight: 800,
          letterSpacing: brandSize * 0.2,
          textTransform: 'uppercase',
          marginBottom: Math.round(titleSize * 0.22),
        }}
      >
        <span
          style={{
            width: Math.round(brandSize * 0.55),
            height: Math.round(brandSize * 0.55),
            borderRadius: '50%',
            background: accentColor,
            boxShadow: `0 0 ${Math.round(brandSize * 1.2)}px ${accentColor}`,
          }}
        />
        {brand}
        {showBadge && badge ? (
          <span
            style={{
              marginLeft: Math.round(brandSize * 0.4),
              padding: `${Math.round(brandSize * 0.3)}px ${Math.round(brandSize * 0.62)}px`,
              borderRadius: 999,
              background: rgba(accentColor, 0.16),
              border: `1px solid ${rgba(accentColor, 0.55)}`,
              color: accentColor,
              fontSize: Math.max(10, Math.round(brandSize * 0.72)),
              letterSpacing: brandSize * 0.12,
              opacity: badgeEnter.opacity,
              transform: `scale(${badgeEnter.scale})`,
            }}
          >
            {badge}
          </span>
        ) : null}
      </div>
      <div
        style={{
          fontSize: titleSize,
          lineHeight: 0.98,
          fontWeight: 850,
          letterSpacing: -titleSize * 0.045,
          color: textColor,
          textShadow: `0 ${Math.round(titleSize * 0.05)}px ${Math.round(titleSize * 0.28)}px ${rgba('#000000', 0.5)}`,
        }}
      >
        {title}
      </div>
      <div
        style={{
          marginTop: Math.round(titleSize * 0.26),
          fontSize: subSize,
          lineHeight: 1.42,
          color: rgba(textColor, 0.76),
          fontWeight: 500,
        }}
      >
        {subtitle}
      </div>
      {showPrice && price ? (
        <div
          style={{
            marginTop: Math.round(titleSize * 0.32),
            display: 'inline-flex',
            alignItems: 'baseline',
            gap: Math.round(priceSize * 0.18),
            fontSize: priceSize,
            fontWeight: 850,
            color: accentColor,
            letterSpacing: -priceSize * 0.03,
          }}
        >
          <span
            style={{
              fontSize: Math.round(priceSize * 0.4),
              color: rgba(textColor, 0.62),
              letterSpacing: priceSize * 0.1,
              textTransform: 'uppercase',
            }}
          >
            From
          </span>
          {price}
        </div>
      ) : null}
    </div>
  );

  return (
    <AbsoluteFill style={{opacity: out}}>
      <GradientBackground
        primaryColor={primaryColor}
        accentColor={accentColor}
        backgroundColor={backgroundColor}
        intensity={0.82}
        speed={0.65}
      />
      <AbsoluteFill
        style={{
          fontFamily,
          color: textColor,
          paddingLeft: safe.x,
          paddingRight: safe.x,
          paddingTop: safe.y,
          paddingBottom: safe.y,
          display: 'flex',
          flexDirection: portrait ? 'column' : 'row',
          alignItems: 'center',
          justifyContent: portrait ? 'center' : 'space-between',
          gap: Math.round(minSide * (portrait ? 0.035 : 0.01)),
          boxSizing: 'border-box',
        }}
      >
        {portrait ? (
          <>
            {stage}
            {copy}
          </>
        ) : (
          <>
            {copy}
            {stage}
          </>
        )}
      </AbsoluteFill>
    </AbsoluteFill>
  );
};
