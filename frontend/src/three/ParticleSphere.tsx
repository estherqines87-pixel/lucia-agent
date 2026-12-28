// ============================================================
// 暖金粒子球（阶段一·录屏「星球」预设的感觉）数千发光粒子分布在球面，用 3D simplex 噪声扰动半径 → 流动/呼吸/花瓣感；暖
// 金→橙红渐变 + 加法混合 + Bloom 辉光。鼠标轻微视差。reduceMotion 时静止。
// ============================================================
import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";

const reduceMotion =
  typeof window !== "undefined" &&
  window.matchMedia &&
  window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// Ashima 3D simplex noise（标准实现，可直接编译）
const SNOISE = `
vec3 mod289(vec3 x){return x - floor(x*(1.0/289.0))*289.0;}
vec4 mod289(vec4 x){return x - floor(x*(1.0/289.0))*289.0;}
vec4 permute(vec4 x){return mod289(((x*34.0)+1.0)*x);}
vec4 taylorInvSqrt(vec4 r){return 1.79284291400159 - 0.85373472095314*r;}
float snoise(vec3 v){
  const vec2 C = vec2(1.0/6.0, 1.0/3.0);
  const vec4 D = vec4(0.0,0.5,1.0,2.0);
  vec3 i  = floor(v + dot(v, C.yyy));
  vec3 x0 = v - i + dot(i, C.xxx);
  vec3 g = step(x0.yzx, x0.xyz);
  vec3 l = 1.0 - g;
  vec3 i1 = min(g.xyz, l.zxy);
  vec3 i2 = max(g.xyz, l.zxy);
  vec3 x1 = x0 - i1 + C.xxx;
  vec3 x2 = x0 - i2 + C.yyy;
  vec3 x3 = x0 - D.yyy;
  i = mod289(i);
  vec4 p = permute( permute( permute(
             i.z + vec4(0.0, i1.z, i2.z, 1.0))
           + i.y + vec4(0.0, i1.y, i2.y, 1.0))
           + i.x + vec4(0.0, i1.x, i2.x, 1.0));
  float n_ = 0.142857142857;
  vec3 ns = n_ * D.wyz - D.xzx;
  vec4 j = p - 49.0 * floor(p * ns.z * ns.z);
  vec4 x_ = floor(j * ns.z);
  vec4 y_ = floor(j - 7.0 * x_);
  vec4 x = x_ *ns.x + ns.yyyy;
  vec4 y = y_ *ns.x + ns.yyyy;
  vec4 h = 1.0 - abs(x) - abs(y);
  vec4 b0 = vec4(x.xy, y.xy);
  vec4 b1 = vec4(x.zw, y.zw);
  vec4 s0 = floor(b0)*2.0 + 1.0;
  vec4 s1 = floor(b1)*2.0 + 1.0;
  vec4 sh = -step(h, vec4(0.0));
  vec4 a0 = b0.xzyw + s0.xzyw*sh.xxyy;
  vec4 a1 = b1.xzyw + s1.xzyw*sh.zzww;
  vec3 p0 = vec3(a0.xy,h.x);
  vec3 p1 = vec3(a0.zw,h.y);
  vec3 p2 = vec3(a1.xy,h.z);
  vec3 p3 = vec3(a1.zw,h.w);
  vec4 norm = taylorInvSqrt(vec4(dot(p0,p0), dot(p1,p1), dot(p2,p2), dot(p3,p3)));
  p0 *= norm.x; p1 *= norm.y; p2 *= norm.z; p3 *= norm.w;
  vec4 m = max(0.6 - vec4(dot(x0,x0), dot(x1,x1), dot(x2,x2), dot(x3,x3)), 0.0);
  m = m * m;
  return 42.0 * dot(m*m, vec4(dot(p0,x0), dot(p1,x1), dot(p2,x2), dot(p3,x3)));
}`;

const VERT = `
${SNOISE}
uniform float uTime;
uniform float uSize;
uniform float uAmp;
attribute float aScale;
varying float vGlow;
void main(){
  vec3 dir = normalize(position);
  float n  = snoise(dir * 1.5 + uTime * 0.12);
  float n2 = snoise(dir * 3.4 - uTime * 0.09);
  float disp = 0.62 * n + 0.30 * n2;          // 主+细 两层噪声
  vec3 pos = position * (1.0 + disp * uAmp);   // 沿半径扰动 → 花瓣/起伏
  vGlow = smoothstep(-0.35, 0.75, disp);       // 凸起处更亮（高光流动）
  vec4 mv = modelViewMatrix * vec4(pos, 1.0);
  gl_PointSize = uSize * aScale * (300.0 / -mv.z);
  gl_Position = projectionMatrix * mv;
}`;

const FRAG = `
precision highp float;
uniform vec3 uColorCore;
uniform vec3 uColorEdge;
varying float vGlow;
void main(){
  float d = length(gl_PointCoord - 0.5);
  if (d > 0.5) discard;                        // 圆形软点
  float a = smoothstep(0.5, 0.0, d);
  vec3 col = mix(uColorEdge, uColorCore, vGlow);
  gl_FragColor = vec4(col, a * 0.92);
}`;

export default function ParticleSphere({
  count = 11000, radius = 2.25, size = 16, amp = 0.42,
  core = "#ffe6b8", edge = "#d05a2e",
}: {
  count?: number; radius?: number; size?: number; amp?: number; core?: string; edge?: string;
}) {
  const ref = useRef<THREE.Points>(null);
  const mat = useRef<THREE.ShaderMaterial>(null);

  // Fibonacci 球面均匀分布 + 随机点尺寸
  const { positions, scales } = useMemo(() => {
    const positions = new Float32Array(count * 3);
    const scales = new Float32Array(count);
    const golden = Math.PI * (3 - Math.sqrt(5));
    for (let i = 0; i < count; i++) {
      const y = 1 - (i / (count - 1)) * 2;
      const r = Math.sqrt(Math.max(0, 1 - y * y));
      const phi = i * golden;
      positions[i * 3] = Math.cos(phi) * r * radius;
      positions[i * 3 + 1] = y * radius;
      positions[i * 3 + 2] = Math.sin(phi) * r * radius;
      scales[i] = 0.45 + Math.random() * 1.7;
    }
    return { positions, scales };
  }, [count, radius]);

  const uniforms = useMemo(() => ({
    uTime: { value: 0 }, uSize: { value: size }, uAmp: { value: amp },
    uColorCore: { value: new THREE.Color(core) },
    uColorEdge: { value: new THREE.Color(edge) },
  }), [size, amp, core, edge]);

  useFrame((state, dt) => {
    if (mat.current && !reduceMotion) mat.current.uniforms.uTime.value += dt;
    if (ref.current) {
      if (!reduceMotion) ref.current.rotation.y += dt * 0.045;
      // 鼠标轻微视差（整球微倾）
      const p = state.pointer;
      ref.current.rotation.x += (p.y * 0.18 - ref.current.rotation.x) * Math.min(1, dt * 2);
    }
  });

  return (
    <points ref={ref}>
      <bufferGeometry>
        <bufferAttribute attach="attributes-position" args={[positions, 3]} />
        <bufferAttribute attach="attributes-aScale" args={[scales, 1]} />
      </bufferGeometry>
      <shaderMaterial
        ref={mat} vertexShader={VERT} fragmentShader={FRAG} uniforms={uniforms}
        transparent depthWrite={false} blending={THREE.AdditiveBlending}
      />
    </points>
  );
}
