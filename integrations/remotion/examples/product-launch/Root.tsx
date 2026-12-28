import React from 'react';
import {Composition, registerRoot} from 'remotion';
import {ProductLaunchComposition, productLaunchDefaults} from './Composition';

const Root: React.FC = () => (
  <Composition
    id="ProductLaunch"
    component={ProductLaunchComposition}
    durationInFrames={150}
    fps={30.0}
    width={1920}
    height={1080}
    defaultProps={productLaunchDefaults}
  />
);

registerRoot(Root);
