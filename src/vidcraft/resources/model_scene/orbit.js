const {
  AmbientLight, Box3, DirectionalLight, GLTFLoader, Group, PerspectiveCamera,
  Scene, Vector3, WebGLRenderer,
} = window.VidCraftThree;
const { duration, defaults } = window.__vcOrbitConfig;

let renderer;
let scene;
let camera;
let key;
let fill;
let pivot;
let model;
let loaded;

function setup() {
  renderer = new WebGLRenderer({ alpha: true, antialias: true, preserveDrawingBuffer: true });
  renderer.setClearColor(0x000000, 0);
  renderer.setPixelRatio(1);
  renderer.setSize(innerWidth, innerHeight);
  document.body.appendChild(renderer.domElement);

  scene = new Scene();
  pivot = new Group();
  model = new Group();
  pivot.add(model);
  scene.add(pivot);
  camera = new PerspectiveCamera(35, innerWidth / innerHeight, 0.05, 40);
  key = new DirectionalLight(0xfff4e2, defaults.key_light);
  key.position.set(3, 4, 4);
  fill = new AmbientLight(0xddeaff, defaults.fill_light);
  const rim = new DirectionalLight(0xffffff, 1.5);
  rim.position.set(-3, 2, -4);
  scene.add(key, fill, rim);
}

async function loadModel() {
  const encoded = window.__VCM_MODELS__?.model;
  if (!encoded) {
    throw new Error("Product Orbit requires a project GLB in the model slot");
  }
  const bytes = Uint8Array.from(atob(encoded), (char) => char.charCodeAt(0));
  const loader = new GLTFLoader();
  const gltf = await loader.parseAsync(bytes.buffer, "");
  const bounds = new Box3().setFromObject(gltf.scene);
  const dimensions = bounds.getSize(new Vector3());
  const size = Math.max(dimensions.x, dimensions.y, dimensions.z);
  if (!Number.isFinite(size) || size < 1e-9) {
    throw new Error("GLB has no finite renderable bounds");
  }
  const center = bounds.getCenter(new Vector3());
  const centered = new Group();
  centered.position.copy(center).negate();
  centered.add(gltf.scene);
  model.add(centered);
  model.scale.setScalar(2 / size);
}

const radians = (degrees) => degrees * Math.PI / 180;

function sample(keys, property, frame, initial) {
  let leftFrame = 0;
  let left = initial;
  for (const key of keys) {
    if (key[property] == null) continue;
    if (key.frame > frame) {
      const proportion = (frame - leftFrame) / (key.frame - leftFrame);
      return left + (key[property] - left) * proportion;
    }
    left = key[property];
    leftFrame = key.frame;
  }
  return left;
}

window.VidCraft = {
  async seek(frame) {
    if (!renderer) setup();
    loaded ??= loadModel();
    await loaded;
    const props = { ...defaults, ...window.__VCM_PROPS__ };
    const progress = frame / Math.max(1, duration - 1);
    const keys = props.keyframes;
    const yaw = keys.some((key) => key.yaw != null)
      ? sample(keys, "yaw", frame, props.start_yaw)
      : props.start_yaw + props.orbit_degrees * progress;
    pivot.rotation.y = radians(yaw);
    pivot.position.set(sample(keys, "object_x", frame, props.object_x),
      sample(keys, "object_y", frame, props.object_y), 0);
    pivot.scale.setScalar(sample(keys, "object_scale", frame, props.object_scale));
    const pitch = radians(sample(keys, "camera_pitch", frame, props.camera_pitch));
    const aspectFit = Math.max(1, innerHeight / innerWidth);
    const distance = sample(keys, "camera_distance", frame, props.camera_distance) * aspectFit;
    camera.position.set(0, Math.sin(pitch) * distance, Math.cos(pitch) * distance);
    camera.lookAt(0, 0, 0);
    key.intensity = sample(keys, "key_light", frame, props.key_light);
    fill.intensity = sample(keys, "fill_light", frame, props.fill_light);
    renderer.render(scene, camera);
    const gl = renderer.getContext();
    if (gl.isContextLost()) throw new Error("WebGL2 context lost while rendering the GLB");
    gl.finish();
  },
};
