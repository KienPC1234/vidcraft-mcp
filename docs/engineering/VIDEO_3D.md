# 3D motion graphics in Code Video

## Product Orbit workflow

1. Search with `asset_provider(action="search", asset_role="model_3d")`,
   review the license and acquire the GLB into the project. Alternatively
   ingest a user-supplied GLB. Use `asset_inspect` to read its project ID
   and geometry and texture counts.
2. Call `codevideo(action="model_scene", project_id=..., duration_frames=90)`.
   The result provides the package path, hash, module ID, entrypoint and
   the schema for camera and lighting props. Request trust for the hash
   with `codevideo(action="trust_request")`, then approve it locally
   using `vidcraft codevideo trust <hash>`.
3. Preview with `codevideo(action="preview")`, the package path, the project ID,
   and `bindings={"model": "<asset_id>"}`. Use `start_yaw`, `orbit_degrees`,
   `camera_pitch`, `camera_distance`, `key_light`, and `fill_light` for
   the scene. Seek different frame indices to inspect the result.
4. In one dry-run and commit, add an overlay track if needed, then use
   `add_vcm_clip` with the returned module ID, hash, entrypoint, and the
   same binding and props. Place the overlay above the footage and follow
   the normal preview, strict QA and export flow. Commercial export checks
   provenance of the bound GLB. [MCP workflow](../MCP_WORKFLOW.md)

The first template rotates the model at a constant rate over the scene's
duration. It supports uncompressed triangle meshes with embedded JPEG, PNG
or WebP textures. GLB input is capped at 16 MiB, 300,000 triangles and
24 million texture pixels. Skinned meshes, morph targets and compressed
meshes/textures require additional support. The template uses the model's
static pose. Frame preview needs managed Chromium with WebGL2.

The offline renderer bundle uses Three.js 0.180.0 and GLTFLoader under MIT.
It was generated with esbuild 0.21.0 from an entry exporting
`AmbientLight`, `Box3`, `DirectionalLight`, `Group`, `PerspectiveCamera`,
`Scene`, `Vector3`, and `WebGLRenderer` from `three`, and `GLTFLoader`
from `three/addons/loaders/GLTFLoader.js`. Build flags are
`--bundle --format=iife --global-name=VidCraftThree --target=es2022 --minify --legal-comments=inline`.
[Upstream release](https://github.com/mrdoob/three.js/tree/r180) ·
[Bundled license](../../src/vidcraft/resources/model_scene/THREE_LICENSE.txt)

## Browser foundation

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
| Programmatic 3D video | Remotion connects React Three Fiber to the frame clock and provides a project template. [Three integration](https://www.remotion.dev/docs/three) · [Template](https://www.remotion.dev/templates/three) | Expand beyond Product Orbit to multiple scene templates, richer animation and reusable scene controls |
| Product animation | Spline exposes keyframed transforms and materials and exports the chosen timeline as video. [Timeline animation](https://docs.spline.design/designing-in-3-d/animation/timeline-animation) | Per-frame camera and light keyframes, animated object transforms, material editing, and an environment-lighting workflow |
| Live-action VFX | Autodesk Flow Studio exposes camera tracking, clean plates, masks and character passes. [Flow Studio features](https://www.autodesk.com/eu/products/flow-studio/features) | A solved 3D camera, occlusion/depth data, and pass-based compositing. Existing footage tracking supplies 2D evidence |

## Next verification and features

Measure P50/P95 frame time and memory for cold and warm 9:16 renders, and
verify alpha-edge parity on Linux and Windows. A bounded follow-up is video
mapped onto a 3D screen using the existing frame-input path. Camera matching,
character motion capture and depth-based occlusion are larger live-action
workflows.
