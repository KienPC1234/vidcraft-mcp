import React from 'react';
import {AbsoluteFill, Sequence} from 'remotion';
import {Callout, ProductReveal} from '@vidcraft/remotion-components';

export type ProductLaunchProps = {
  brand: string;
  title: string;
  subtitle: string;
  price: string;
  badge: string;
  primaryColor: string;
  accentColor: string;
  backgroundColor: string;
  animationStyle: 'spring' | 'fade' | 'slide';
  calloutText: string;
  showCallout: boolean;
};

export const productLaunchDefaults: ProductLaunchProps = {
  brand: 'AURORA',
  title: 'Light, shaped for you.',
  subtitle: 'A cinematic launch built from editable components, deterministic motion and frame-accurate timing.',
  price: '$249',
  badge: 'NEW',
  primaryColor: '#2563EB',
  accentColor: '#22D3EE',
  backgroundColor: '#070B14',
  animationStyle: 'spring',
  calloutText: 'Editable props · Re-render in seconds',
  showCallout: true,
};

export const ProductLaunchComposition: React.FC<ProductLaunchProps> = (props) => {
  return (
    <AbsoluteFill style={{backgroundColor: props.backgroundColor}}>
      <ProductReveal {...props} />
      {props.showCallout ? (
        <Sequence from={74} durationInFrames={72}>
          <Callout
            label="LIVE EDIT"
            text={props.calloutText}
            color={props.accentColor}
            textColor="#F8FAFC"
            backgroundColor={props.backgroundColor}
            position="top-right"
            delayFrames={0}
          />
        </Sequence>
      ) : null}
    </AbsoluteFill>
  );
};

