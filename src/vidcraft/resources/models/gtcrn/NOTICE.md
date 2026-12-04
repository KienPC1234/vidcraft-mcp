# GTCRN ONNX model — provenance

`gtcrn.onnx` is exported once from the upstream MIT-licensed GTCRN
checkpoint (`model_trained_on_dns3.tar`) and shipped so runtime inference
needs only `onnxruntime` + numpy — **no PyTorch**.

- Upstream: https://github.com/Xiaobin-Rong/gtcrn (MIT, © 2024 Rong Xiaobin)
- Model: DNS3 checkpoint, streaming (`StreamGTCRN`) graph
- Export: `torch.onnx.export(..., opset_version=11, external_data=False)`,
  weights inlined (single file)
- sha256: `03a7f565a57ef4aef6587c4c7fe3604933ac97ca0cd125c000a62fcd058098c5`
- size: 1,378,155 bytes
- Contract: 16 kHz mono float32, STFT 512/256 sqrt-Hann, internal caches
- Parity: STFT vs torch 3.9e-6; ONNX vs torch streaming 2.1e-5; end-to-end
  vs the upstream streaming reference: max abs 3.1e-5, corr 0.99999997
  (`tests/test_audio_clean_gtcrn.py`).

The ONNX format is an open standard; this file is the only model artefact
needed at render time.
