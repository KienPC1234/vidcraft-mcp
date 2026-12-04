# RNNoise model — provenance and license

`voice.rnnn` is the `cb.rnnn` model from
https://github.com/GregorR/rnnoise-models (directory
`conjoined-burgers-2018-08-28/`), used by FFmpeg's `arnndn` filter.

- sha256: `f1357c4e5be9dee8467bead486dfced2d75b640c26ad0b594fa7f102322371d9`
- size: 299741 bytes
- upstream statement: "With the exception of the tools/ directory and this
  file, none of this work is creative and thus none of it is subject to
  copyright." (rnnoise-models README)
- RNNoise itself (xiph/rnnoise) is BSD-3-Clause.

Bundled so the offline renderer can denoise without a network call or a
Python ML dependency. Replace by placing another `.rnnn` at the same path and
updating this file plus the sha in `docs/AUDIO_CLEAN.md`.
