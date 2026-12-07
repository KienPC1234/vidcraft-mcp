# 3D motion graphics in Code Video

VIDCraft can bundle local `.glb` and `.gltf` files in a VCM package. A trusted
scene can draw into a browser canvas, seek by integer frame and return
transparent RGBA for timeline compositing. A Linux smoke experiment rendered
a WebGL2 triangle rotated in depth through the managed Chromium executor.
Frame 0 produced identical RGBA before and after frame 7, and the background
stayed transparent. This verifies the browser path for that scene.
[Package rules](../../src/vidcraft/codevideo/package.py) ·
[Browser capture](../../src/vidcraft/render/browser_executor.py)

## Gaps by workflow

| Workflow | Current reference | VIDCraft gap |
|---|---|---|
| Programmatic 3D video | Remotion connects React Three Fiber to the frame clock and provides a project template. [Three integration](https://www.remotion.dev/docs/three) · [Template](https://www.remotion.dev/templates/three) | A supported Three.js adapter, GLB loading with typed errors, and a starter scene an agent can edit through props |
| Product animation | Spline exposes keyframed transforms and materials and exports the chosen timeline as video. [Timeline animation](https://docs.spline.design/designing-in-3-d/animation/timeline-animation) | Typed camera, light, object and material controls. Models also lack a first-class project asset role with hashes and rights checks |
| Live-action VFX | Autodesk Flow Studio exposes camera tracking, clean plates, masks and character passes. [Flow Studio features](https://www.autodesk.com/eu/products/flow-studio/features) | A solved 3D camera, occlusion/depth data, and pass-based compositing. Existing footage tracking supplies 2D evidence |

## Suggested first release

1. Ship one local GLB product reveal as a transparent VCM overlay over real
   footage. Use a pinned Three.js adapter and a self-contained model. Start
   with a perspective camera, object transforms, basic PBR materials and
   explicit lights. Accept frame-indexed keyframes for camera and object
   motion through the existing VCM props. [Three.js GLTFLoader](https://threejs.org/docs/pages/GLTFLoader.html)
2. Treat the model and its textures as versioned assets. Verify license and
   checksums before loading and bind only approved local references. Enforce
   limits for decoded textures, geometry and frame size. Surface renderer
   capability and typed errors for unsupported glTF extensions or lost
   WebGL contexts.
3. Verify the same scene through frame preview, overlay composition and a
   9:16 export. Check duration, alpha edges against light and dark footage,
   and out-of-order seeks. Record P50/P95 frame time and memory for cold and
   warm renders. Use per-platform visual tolerances on Windows, macOS and
   Linux before advertising the feature as tested.

Once that overlay works, a bounded follow-up is video mapped onto a 3D screen
using the existing frame-input path. Camera matching, character motion
capture and depth-based occlusion are larger live-action workflows.
