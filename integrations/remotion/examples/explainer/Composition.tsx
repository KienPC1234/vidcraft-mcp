import React from 'react';
import {AbsoluteFill, Sequence} from 'remotion';
import {
  AnimatedCounter,
  BarChart,
  GradientBackground,
  SceneTransition,
} from '@vidcraft/remotion-components';

export type ExplainerProps = {
  title: string;
  subtitle: string;
  primaryColor: string;
  accentColor: string;
  backgroundColor: string;
  counterLabel: string;
  counterValue: number;
  counterSuffix: string;
  counterDecimals: number;
};

export const explainerDefaults: ExplainerProps = {
  title: 'From brief to finished film',
  subtitle: 'Every frame stays editable, deterministic and cheap to revise.',
  primaryColor: '#2563EB',
  accentColor: '#22D3EE',
  backgroundColor: '#070B14',
  counterLabel: 'Faster revisions',
  counterValue: 3.4,
  counterSuffix: '×',
  counterDecimals: 1,
};

export const ExplainerComposition: React.FC<ExplainerProps> = (props) => {
  return (
    <AbsoluteFill style={{backgroundColor: props.backgroundColor}}>
      <Sequence from={0} durationInFrames={96}>
        <SceneTransition mode="fade" enterFrames={10} exitFrames={10}>
          <BarChart
            title={props.title}
            subtitle={props.subtitle}
            data={[
              {label: 'Q1', value: 32},
              {label: 'Q2', value: 48},
              {label: 'Q3', value: 61},
              {label: 'Q4', value: 84},
            ]}
            primaryColor={props.primaryColor}
            accentColor={props.accentColor}
            backgroundColor={props.backgroundColor}
            highlightIndex={3}
            unit="K"
            startFrame={4}
            staggerFrames={6}
          />
        </SceneTransition>
      </Sequence>
      <Sequence from={92} durationInFrames={88}>
        <SceneTransition mode="slide" direction="left" enterFrames={12} exitFrames={10}>
          <GradientBackground
            primaryColor={props.primaryColor}
            accentColor={props.accentColor}
            backgroundColor={props.backgroundColor}
            intensity={0.72}
            speed={0.55}
          />
          <AnimatedCounter
            value={props.counterValue}
            suffix={props.counterSuffix}
            decimals={props.counterDecimals}
            label={props.counterLabel}
            subtitle={props.subtitle}
            color={props.accentColor}
            accentColor="#FDE047"
            textColor="#F8FAFC"
            backgroundColor="transparent"
            align="center"
            startFrame={6}
            durationFrames={38}
          />
        </SceneTransition>
      </Sequence>
    </AbsoluteFill>
  );
};

