import React from 'react';
import {AbsoluteFill} from 'remotion';
import {
  AnimatedTitle,
  GradientBackground,
  KineticCaption,
  type CaptionWord,
} from '@vidcraft/remotion-components';

export type VietnameseShortProps = {
  eyebrow: string;
  title: string;
  primaryColor: string;
  accentColor: string;
  highlightColor: string;
  backgroundColor: string;
  safeAreaBottomPct: number;
  words: CaptionWord[];
};

export const vietnameseShortDefaults: VietnameseShortProps = {
  eyebrow: 'VIDCRAFT',
  title: 'Video AI dễ như viết chữ',
  primaryColor: '#7C3AED',
  accentColor: '#22D3EE',
  highlightColor: '#FDE047',
  backgroundColor: '#090B16',
  safeAreaBottomPct: 0.2,
  words: [
    {text: 'Tạo', start_ms: 0, end_ms: 520},
    {text: 'video', start_ms: 520, end_ms: 1050, highlight: true},
    {text: 'chuyên', start_ms: 1050, end_ms: 1580},
    {text: 'nghiệp', start_ms: 1580, end_ms: 2150},
    {text: 'bằng', start_ms: 2250, end_ms: 2700},
    {text: 'ngôn', start_ms: 2700, end_ms: 3150, highlight: true},
    {text: 'ngữ', start_ms: 3150, end_ms: 3600, highlight: true},
    {text: 'tự', start_ms: 3600, end_ms: 4000, highlight: true},
    {text: 'nhiên', start_ms: 4000, end_ms: 4500, highlight: true},
    {text: 'Xuất', start_ms: 4550, end_ms: 4900},
    {text: 'bản', start_ms: 4900, end_ms: 5200},
    {text: 'trong', start_ms: 5200, end_ms: 5600},
    {text: 'vài', start_ms: 5600, end_ms: 6000},
    {text: 'phút', start_ms: 6000, end_ms: 6600, highlight: true},
  ],
};

export const VietnameseShortComposition: React.FC<VietnameseShortProps> = (props) => {
  return (
    <AbsoluteFill style={{backgroundColor: props.backgroundColor}}>
      <GradientBackground
        primaryColor={props.primaryColor}
        accentColor={props.accentColor}
        backgroundColor={props.backgroundColor}
        intensity={0.9}
        speed={0.7}
      />
      <div style={{position: 'absolute', left: '7%', right: '7%', top: '14%'}}>
        <AnimatedTitle
          eyebrow={props.eyebrow}
          title={props.title}
          subtitle=""
          align="left"
          safeMarginPct={0}
          primaryColor={props.primaryColor}
          accentColor={props.accentColor}
          textColor="#F8FAFC"
          mutedColor="#CBD5E1"
          titleScale={0.66}
          animationStyle="spring"
          showAccentLine
        />
      </div>
      <KineticCaption
        words={props.words}
        textColor="#F8FAFC"
        activeColor="#FFFFFF"
        highlightColor={props.highlightColor}
        backgroundColor={props.backgroundColor}
        accentColor={props.accentColor}
        position="bottom"
        safeAreaBottomPct={props.safeAreaBottomPct}
        maxWidthPct={0.88}
        highlightBackground
      />
    </AbsoluteFill>
  );
};

