// ============================================================
// 电影级 3D 空间 v2「暗调画廊」（True Staging 内核，可控基元实现）
// 深炭暖底 + 顶部天光晕(穹顶渐变) + 抛光反射地面(胶囊倒影) + 体积光束 + 浮尘
// + 漂浮药用胶囊(磨砂半透·Lightformer 反射) + 景深 + 降饱和调色 + 暗角
// 全程不依赖 HDRI 照片：保证任何设备都渲染、调性完全可控。
// ============================================================
import { useMemo, useRef, Suspense } from "react";
import { Canvas, useFrame } from "@react-three/fiber";
import { Environment, Lightformer, MeshReflectorMaterial, Sparkles, Float, AdaptiveDpr } from "@react-three/drei";
import { EffectComposer, Bloom, Vignette, DepthOfField, HueSaturation } from "@react-three/postprocessing";
import * as THREE from "three";
import { CAPSULE_COLORS } from "../theme";

const reduceMotion =
  typeof window !== "undefined" &&
  window.matchMedia &&
  window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// ===== 穹顶渐变背景：顶部天光暖晕 → 底部深炭（暗调大厅）=====
const DOME_VERT = `varying vec3 vP; void main(){ vP = position; gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0);} `;
const DOME_FRAG = `
precision highp float;
varying vec3 vP;
uniform vec3 cTop, cMid, cBot;
void main(){
  float h = normalize(vP).y;          // -1..1
  vec3 col = mix(cMid, cBot, smoothstep(0.0, -0.7, h));
  col = mix(col, cTop, smoothstep(0.05, 0.8, h));
  // 顶偏前的一团柔光（天窗）
  float sky = smoothstep(0.2, 0.95, h) * smoothstep(0.5, -0.2, normalize(vP).z);
  col += vec3(0.10,0.085,0.07) * sky;
  gl_FragColor = vec4(col, 1.0);
}`;
function Dome() {
  const mat = useMemo(() => new THREE.ShaderMaterial({
    vertexShader: DOME_VERT, fragmentShader: DOME_FRAG, side: THREE.BackSide, depthWrite: false,
    uniforms: {
      cTop: { value: new THREE.Color("#6f655b") },  // 天光暖灰
      cMid: { value: new THREE.Color("#3a342e") },  // 墙身
      cBot: { value: new THREE.Color("#1b1814") },  // 暗地
    },
  }), []);
  return <mesh scale={50}><sphereGeometry args={[1, 32, 32]} /><primitive object={mat} attach="material" /></mesh>;
}

// ===== 两色药用胶囊（磨砂半透，吃 Lightformer 反射）=====
const R = 0.42;
const BODY = 0.78;
function HalfCapsule({ color }: { color: string }) {
  const mat = useMemo(() => new THREE.MeshPhysicalMaterial({
    color: new THREE.Color(color), roughness: 0.4, metalness: 0,
    clearcoat: 0.6, clearcoatRoughness: 0.32, iridescence: 0.2, iridescenceIOR: 1.25,
    transmission: 0.5, thickness: 1.2, ior: 1.34,
    attenuationColor: new THREE.Color(color), attenuationDistance: 2.6,
    transparent: true, envMapIntensity: 1.4, sheen: 0.55, sheenColor: new THREE.Color("#fbf3ea"),
  }), [color]);
  return (
    <group>
      <mesh material={mat} position={[0, BODY / 2, 0]} castShadow><cylinderGeometry args={[R, R, BODY, 40, 1, true]} /></mesh>
      <mesh material={mat} position={[0, BODY, 0]} castShadow><sphereGeometry args={[R, 40, 24, 0, Math.PI * 2, 0, Math.PI / 2]} /></mesh>
    </group>
  );
}
function Capsule({ top, bottom, scale = 1 }: { top: string; bottom: string; scale?: number }) {
  return (
    <group scale={scale}>
      <HalfCapsule color={top} />
      <group rotation={[Math.PI, 0, 0]}><HalfCapsule color={bottom} /></group>
      <mesh><cylinderGeometry args={[R * 1.012, R * 1.012, 0.05, 40, 1, true]} /><meshBasicMaterial color="#7a5640" transparent opacity={0.1} side={THREE.DoubleSide} /></mesh>
    </group>
  );
}
function SpinCapsule({ children, rotSpeed }: any) {
  const ref = useRef<THREE.Group>(null);
  useFrame((_, dt) => { if (ref.current && !reduceMotion) ref.current.rotation.y += dt * 0.1 * rotSpeed; });
  return <group ref={ref}>{children}</group>;
}
function CapsuleField({ count = 8 }: { count?: number }) {
  const items = useMemo(() => {
    const rng = (() => { let s = 20260615; return () => ((s = (s * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff); })();
    return Array.from({ length: count }, (_, i) => {
      const cc = CAPSULE_COLORS[i % CAPSULE_COLORS.length];
      return {
        key: i,
        pos: [(rng() - 0.5) * 7, -0.2 + rng() * 2.6, -(rng() * 5) + 1] as [number, number, number],
        rot: [rng() * Math.PI, rng() * Math.PI, rng() * Math.PI] as [number, number, number],
        scale: 0.55 + rng() * 0.7, speed: 0.6 + rng() * 0.9, rotSpeed: 0.5 + rng() * 0.7,
        top: cc.shell, bottom: cc.core,
      };
    });
  }, [count]);
  return (
    <>
      {items.map((it) => (
        <Float key={it.key} speed={reduceMotion ? 0 : it.speed} rotationIntensity={reduceMotion ? 0 : 0.5} floatIntensity={reduceMotion ? 0 : 0.85}>
          <group position={it.pos} rotation={it.rot}>
            <SpinCapsule rotSpeed={it.rotSpeed}><Capsule top={it.top} bottom={it.bottom} scale={it.scale} /></SpinCapsule>
          </group>
        </Float>
      ))}
    </>
  );
}

// ===== 抛光反射地面（True Staging 签名）=====
function Floor() {
  return (
    <mesh rotation={[-Math.PI / 2, 0, 0]} position={[0, -1.55, 0]} receiveShadow>
      <planeGeometry args={[70, 70]} />
      <MeshReflectorMaterial
        resolution={512} blur={[300, 90]} mixBlur={1.1} mixStrength={28}
        depthScale={1.1} minDepthThreshold={0.3} maxDepthThreshold={1.2}
        roughness={0.92} color="#231f1b" metalness={0.55} mirror={0.6}
      />
    </mesh>
  );
}

// ===== 体积光束（天光斜射）=====
function LightShaft() {
  const mat = useMemo(() => new THREE.MeshBasicMaterial({ color: new THREE.Color("#fbe9cf"), transparent: true, opacity: 0.05, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide }), []);
  return (
    <group position={[-1.5, 4.5, -2]} rotation={[0, 0, 0.22]}>
      <mesh material={mat} position={[0, -3, 0]}><coneGeometry args={[3.4, 9, 32, 1, true]} /></mesh>
    </group>
  );
}

function Rig({ group }: { group: React.RefObject<THREE.Group | null> }) {
  useFrame((state, dt) => {
    if (reduceMotion) return;
    const { pointer, camera } = state;
    const k = Math.min(1, dt * 1.5);
    camera.position.x += (pointer.x * 0.55 - camera.position.x) * k;
    camera.position.y += (0.35 + pointer.y * 0.22 - camera.position.y) * k;
    camera.lookAt(0, 0.35, -1.5);
    if (group.current) group.current.rotation.y += ((pointer.x * 0.1) - group.current.rotation.y) * k;
  });
  return null;
}

function Effects({ on }: { on: boolean }) {
  if (!on) return null;
  return (
    <EffectComposer multisampling={4} enableNormalPass={false}>
      <DepthOfField focusDistance={0.02} focalLength={0.024} bokehScale={2.6} height={480} />
      <Bloom intensity={0.5} luminanceThreshold={0.62} luminanceSmoothing={0.5} mipmapBlur radius={0.82} />
      <HueSaturation saturation={-0.24} />
      <Vignette eskil={false} offset={0.32} darkness={0.5} />
    </EffectComposer>
  );
}

export type StageProps = { intensity?: number; effects?: boolean; capsules?: number; className?: string };

export default function Stage({ intensity = 1, effects = true, capsules = 8, className }: StageProps) {
  const group = useRef<THREE.Group>(null);
  return (
    <div className={className} style={{ position: "fixed", inset: 0, zIndex: 0, pointerEvents: "none", opacity: intensity, transition: "opacity 1.2s ease" }}>
      <Canvas
        shadows
        dpr={[1, Math.min(2, typeof window !== "undefined" ? window.devicePixelRatio : 1)]}
        gl={{ antialias: true, alpha: false, powerPreference: "high-performance", toneMapping: THREE.ACESFilmicToneMapping, toneMappingExposure: 0.95 }}
        camera={{ position: [0, 0.4, 8], fov: 42 }}
      >
        <Suspense fallback={null}>
          <Dome />
          <fog attach="fog" args={["#241f1a", 11, 32]} />
          {/* 程序化柔光环境（反射来源，软件可渲染，不用 HDRI 照片）*/}
          <Environment resolution={128} frames={1}>
            <Lightformer form="rect" intensity={2.4} color="#fff0dd" position={[0, 5, 1]} scale={[10, 6, 1]} />
            <Lightformer form="rect" intensity={0.8} color="#caa98e" position={[-6, 1, 3]} scale={[5, 8, 1]} />
            <Lightformer form="ring" intensity={1.0} color="#fffaf2" position={[5, 3, -4]} scale={3} />
          </Environment>
          <ambientLight intensity={0.25} />
          <directionalLight position={[-3, 8, 2]} intensity={1.7} color="#fff2e2" castShadow shadow-mapSize={[1024, 1024]} shadow-bias={-0.0004} />
          <Floor />
          <LightShaft />
          <group ref={group}><CapsuleField count={capsules} /></group>
          <Sparkles count={60} scale={[10, 7, 6]} position={[-1, 1.6, -1]} size={2.4} speed={reduceMotion ? 0 : 0.22} color="#f2e2c9" opacity={0.6} />
          <Rig group={group} />
          <Effects on={effects} />
          <AdaptiveDpr pixelated />
        </Suspense>
      </Canvas>
    </div>
  );
}
