import React from 'react';
import {AbsoluteFill} from 'remotion';
import {Callout, LowerThird} from '@vidcraft/remotion-components';

export type LowerThirdOverlayProps = {
  name: string;
  role: string;
  eyebrow: string;
  accentColor: string;
  primaryColor: string;
  textColor: string;
  backgroundColor: string;
};

export const lowerThirdOverlayDefaults: LowerThirdOverlayProps = {
  name: 'Nguyễn Minh Anh',
  role: 'Creative Director',
  eyebrow: 'LIVE FROM STUDIO',
  accentColor: '#22D3EE',
  primaryColor: '#2563EB',
  textColor: '#F8FAFC',
  backgroundColor: '#0B1220',
};

export const LowerThirdOverlayComposition: React.FC<LowerThirdOverlayProps> = (props) => {
  return (
    <AbsoluteFill style={{backgroundColor: 'transparent'}}>
      <Callout
        label="ON AIR"
        text={props.eyebrow}
        color={props.accentColor}
        textColor={props.textColor}
        backgroundColor={props.backgroundColor}
        position="top-left"
        pointer
        delayFrames={4}
      />
      <LowerThird
        name={props.name}
        role={props.role}
        accentColor={props.accentColor}
        primaryColor={props.primaryColor}
        textColor={props.textColor}
        backgroundColor={props.backgroundColor}
        delayFrames={6}
      />
    </AbsoluteFill>
  );
};

