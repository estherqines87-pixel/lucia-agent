// ============================================================
// 胶囊开启入场（想法）：一颗大药用胶囊裂开 → 暖光与粒子迸发 →相机推进穿过缝隙 → 暖白闪场 → 进入 Dashboard（True Staging
// 传送门感）自计时 ~2.9s 的 R3F 场景；与外层 DOM 闪场 + 安全计时配合（在 App 里）。
// ============================================================
import { useMemo, useRef } from "react";
import { Canvas, useFrame } from "@react-three/fiber";
import { EffectComposer, Bloom } from "@react-three/postprocessing";
import * as THREE from "three";

const R = 1.05;
const BODY = 1.7;
const clamp01 = (x: number) => Math.max(0, Math.min(1, x));
const easeOut = (x: number) => 1 - Math.pow(1 - x, 3);
const easeInOut = (x: number) => (x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2);

function halfGeo() {
  // 圆柱 + 半球穹顶；开口在 y=0，沿 +y 延伸（与主场景一致）
  const cyl = new THREE.CylinderGeometry(R, R, BODY, 48, 1, true);
  cyl.translate(0, BODY / 2, 0);
  const dome = new THREE.SphereGeometry(R, 48, 28, 0, Math.PI * 2, 0, Math.PI / 2);
  dome.translate(0, BODY, 0);
  return { cyl, dome };
}

function PortalScene() {
  const top = useRef<THREE.Group>(null);
  const bot = useRef<THREE.Group>(null);
  const spin = useRef<THREE.Group>(null);
  const core = useRef<THREE.Mesh>(null);
  const pts = useRef<THREE.Points>(null);

  const { cyl, dome } = useMemo(halfGeo, []);
  const matTop = useMemo(() => new THREE.MeshPhysicalMaterial({ color: new THREE.Color("#ece2d4"), roughness: 0.42, clearcoat: 0.45, clearcoatRoughness: 0.38, iridescence: 0.18, iridescenceIOR: 1.25, transmission: 0.5, thickness: 1.2, ior: 1.34, transparent: true, envMapIntensity: 1, sheen: 0.6, sheenColor: new THREE.Color("#fbf3ea") }), []);
  const matBot = useMemo(() => new THREE.MeshPhysicalMaterial({ color: new THREE.Color("#bd8468"), roughness: 0.44, clearcoat: 0.45, clearcoatRoughness: 0.4, iridescence: 0.18, iridescenceIOR: 1.25, transmission: 0.5, thickness: 1.2, ior: 1.34, transparent: true, envMapIntensity: 1, sheen: 0.6, sheenColor: new THREE.Color("#f2dcc9") }), []);
  const coreMat = useMemo(() => new THREE.MeshBasicMaterial({ color: new THREE.Color("#fbe8cf"), transparent: true, opacity: 0, blending: THREE.AdditiveBlending, depthWrite: false }), []);

  // 迸发粒子
  const burst = useMemo(() => {
    const n = 700;
    const g = new THREE.BufferGeometry();
    const pos = new Float32Array(n * 3);
    const dir = new Float32Array(n * 3);
    let s = 7321;
    const rng = () => ((s = (s * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff);
    for (let i = 0; i < n; i++) {
      const th = rng() * Math.PI * 2, ph = Math.acos(rng() * 2 - 1), r = 0.2 + rng() * 0.3;
      const dx = Math.sin(ph) * Math.cos(th), dy = Math.cos(ph), dz = Math.sin(ph) * Math.sin(th);
      pos[i * 3] = dx * r; pos[i * 3 + 1] = dy * r; pos[i * 3 + 2] = dz * r;
      dir[i * 3] = dx; dir[i * 3 + 1] = dy; dir[i * 3 + 2] = dz;
    }
    g.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    (g as any)._dir = dir;
    return g;
  }, []);
  const burstMat = useMemo(() => new THREE.PointsMaterial({ size: 0.055, color: new THREE.Color("#dcc6ad"), transparent: true, opacity: 0, sizeAttenuation: true, blending: THREE.AdditiveBlending, depthWrite: false }), []);

  useFrame((state) => {
    const t = state.clock.getElapsedTime();
    const open = easeOut(clamp01((t - 0.55) / 1.15));     // 裂开
    const dolly = easeInOut(clamp01((t - 0.5) / 2.05));    // 推进
    // 两半滑开
    if (top.current) { top.current.position.y = open * 2.5; top.current.rotation.z = open * 0.12; }
    if (bot.current) { bot.current.position.y = -open * 2.5; bot.current.rotation.z = -open * 0.12; }
    if (spin.current) spin.current.rotation.y = t * 0.35;
    // 暖光核
    if (core.current) { core.current.scale.setScalar(0.15 + open * 3.2); }
    coreMat.opacity = open * 0.9;
    // 粒子迸发
    if (pts.current) {
      const arr = (burst.attributes.position as THREE.BufferAttribute).array as Float32Array;
      const dir = (burst as any)._dir as Float32Array;
      const spread = open * 6;
      for (let i = 0; i < arr.length; i += 3) {
        arr[i] = dir[i] * (0.3 + spread);
        arr[i + 1] = dir[i + 1] * (0.3 + spread);
        arr[i + 2] = dir[i + 2] * (0.3 + spread);
      }
      (burst.attributes.position as THREE.BufferAttribute).needsUpdate = true;
      burstMat.opacity = Math.sin(open * Math.PI) * 0.8;
    }
    // 相机推进穿过
    const cz = THREE.MathUtils.lerp(8.5, 0.3, dolly);
    state.camera.position.set(Math.sin(t * 0.25) * 0.18, Math.sin(t * 0.2) * 0.1, cz);
    state.camera.lookAt(0, 0, 0);
  });

  return (
    <>
      <ambientLight intensity={0.7} />
      <directionalLight position={[4, 6, 6]} intensity={1.4} color="#fff0e2" />
      <directionalLight position={[-5, -3, 2]} intensity={0.5} color="#e7b491" />
      <pointLight position={[0, 0, 0]} intensity={2.2} color="#ffdcae" distance={9} />
      <group ref={spin}>
        <group ref={top}>
          <mesh geometry={cyl} material={matTop} position={[0, 0, 0]} />
          <mesh geometry={dome} material={matTop} position={[0, 0, 0]} />
        </group>
        <group ref={bot} rotation={[Math.PI, 0, 0]}>
          <mesh geometry={cyl} material={matBot} position={[0, 0, 0]} />
          <mesh geometry={dome} material={matBot} position={[0, 0, 0]} />
        </group>
        <mesh ref={core} material={coreMat}>
          <sphereGeometry args={[1, 24, 24]} />
        </mesh>
        <points ref={pts} geometry={burst} material={burstMat} />
      </group>
      <EffectComposer multisampling={4} enableNormalPass={false}>
        <Bloom intensity={0.7} luminanceThreshold={0.55} luminanceSmoothing={0.5} mipmapBlur radius={0.85} />
      </EffectComposer>
    </>
  );
}

export default function CapsulePortal() {
  return (
    <Canvas
      dpr={[1, Math.min(2, typeof window !== "undefined" ? window.devicePixelRatio : 1)]}
      gl={{ antialias: true, alpha: true, powerPreference: "high-performance" }}
      camera={{ position: [0, 0, 8.5], fov: 36 }}
      style={{ position: "fixed", inset: 0, background: "transparent" }}
    >
      <PortalScene />
    </Canvas>
  );
}
