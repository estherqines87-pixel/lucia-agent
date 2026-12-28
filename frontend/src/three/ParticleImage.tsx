// ============================================================
// 图片点阵粒子 + 流体交互（阶段一·对齐 Codrops 的 trail-texture 做法）图片像素→粒子（亮度过滤/点小∝亮度/颜色取图/软点不
// 过曝/入场汇聚）；流体：一张「轨迹纹理」记录鼠标划过的位置（每帧衰减=拖尾），粒子按自己的 uv 采样它，被触到的地方抬起+
// 散开+变亮=流体涟漪跟随鼠标；没人动时一个隐形光点自动游走=自发琉璃流动。参考：
// https://tympanus.net/codrops/2019/01/17/interactive-particles-with-three-js/
// ============================================================
import { useEffect, useMemo, useRef, useState } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";

const reduceMotion =
  typeof window !== "undefined" &&
  window.matchMedia &&
  window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const SNOISE = `
vec3 mod289(vec3 x){return x - floor(x*(1.0/289.0))*289.0;}
vec4 mod289(vec4 x){return x - floor(x*(1.0/289.0))*289.0;}
vec4 permute(vec4 x){return mod289(((x*34.0)+1.0)*x);}
vec4 taylorInvSqrt(vec4 r){return 1.79284291400159 - 0.85373472095314*r;}
float snoise(vec3 v){
  const vec2 C = vec2(1.0/6.0, 1.0/3.0); const vec4 D = vec4(0.0,0.5,1.0,2.0);
  vec3 i=floor(v+dot(v,C.yyy)); vec3 x0=v-i+dot(i,C.xxx);
  vec3 g=step(x0.yzx,x0.xyz); vec3 l=1.0-g; vec3 i1=min(g.xyz,l.zxy); vec3 i2=max(g.xyz,l.zxy);
  vec3 x1=x0-i1+C.xxx; vec3 x2=x0-i2+C.yyy; vec3 x3=x0-D.yyy; i=mod289(i);
  vec4 p=permute(permute(permute(i.z+vec4(0.0,i1.z,i2.z,1.0))+i.y+vec4(0.0,i1.y,i2.y,1.0))+i.x+vec4(0.0,i1.x,i2.x,1.0));
  float n_=0.142857142857; vec3 ns=n_*D.wyz-D.xzx;
  vec4 j=p-49.0*floor(p*ns.z*ns.z); vec4 x_=floor(j*ns.z); vec4 y_=floor(j-7.0*x_);
  vec4 x=x_*ns.x+ns.yyyy; vec4 y=y_*ns.x+ns.yyyy; vec4 h=1.0-abs(x)-abs(y);
  vec4 b0=vec4(x.xy,y.xy); vec4 b1=vec4(x.zw,y.zw);
  vec4 s0=floor(b0)*2.0+1.0; vec4 s1=floor(b1)*2.0+1.0; vec4 sh=-step(h,vec4(0.0));
  vec4 a0=b0.xzyw+s0.xzyw*sh.xxyy; vec4 a1=b1.xzyw+s1.xzyw*sh.zzww;
  vec3 p0=vec3(a0.xy,h.x); vec3 p1=vec3(a0.zw,h.y); vec3 p2=vec3(a1.xy,h.z); vec3 p3=vec3(a1.zw,h.w);
  vec4 norm=taylorInvSqrt(vec4(dot(p0,p0),dot(p1,p1),dot(p2,p2),dot(p3,p3)));
  p0*=norm.x; p1*=norm.y; p2*=norm.z; p3*=norm.w;
  vec4 m=max(0.6-vec4(dot(x0,x0),dot(x1,x1),dot(x2,x2),dot(x3,x3)),0.0); m=m*m;
  return 42.0*dot(m*m,vec4(dot(p0,x0),dot(p1,x1),dot(p2,x2),dot(p3,x3)));
}`;

const VERT = `
${SNOISE}
uniform float uTime; uniform float uSize; uniform float uProgress;
uniform sampler2D uTrail; uniform float uFluidZ; uniform float uFluidXY;
attribute vec3 aColor; attribute float aScale; attribute vec3 aSeed; attribute vec3 aStart; attribute vec2 aUV;
varying vec3 vColor; varying float vL;
void main(){
  vColor = aColor;
  float delay = aSeed.z * 0.45;
  float prog = clamp((uProgress - delay) / (1.0 - delay), 0.0, 1.0);
  prog = prog * prog * (3.0 - 2.0 * prog);
  vec3 target = position;
  // 生命感①：整体缓慢呼吸（从中心胀缩，像活物）
  target *= 1.0 + sin(uTime * 1.25) * 0.026;
  float n  = snoise(target * 0.5 + uTime * 0.18);
  float sw = snoise(target * 0.26 - uTime * 0.12);
  vec3 flow = vec3(snoise(target*0.4+uTime*0.09)*0.03, snoise(target*0.4-uTime*0.09)*0.03, n*0.22);
  // 生命感③：绕中心切向涡流（粒子打旋涌动，不是平移）
  flow.xy += vec2(-target.y, target.x) * sw * 0.02;
  // 流体：采样轨迹纹理（鼠标拖尾 / idle 自发游走），被触到→抬起+按角度散开+变亮
  float t = texture2D(uTrail, aUV).r;
  float ang = aSeed.x * 6.2831853;
  vec3 fluid = vec3(cos(ang), sin(ang), 1.6) * t;
  fluid.xy *= uFluidXY; fluid.z *= uFluidZ;
  vec3 pos = mix(aStart, target + flow + fluid, prog);
  // 生命感②：每颗粒子独立脉动闪烁（星辰/心跳，各有相位）
  float pulse = 0.82 + 0.18 * sin(uTime * 1.7 + aSeed.y * 6.2831853);
  vL = (0.7 + 0.32 * smoothstep(-0.5, 0.75, n) + t * 0.8) * pulse;
  vec4 mv = modelViewMatrix * vec4(pos, 1.0);
  gl_PointSize = uSize * aScale * (7.0 / -mv.z) * (0.5 + 0.5 * prog) * (1.0 + t * 0.6);
  gl_Position = projectionMatrix * mv;
}`;

const FRAG = `
precision highp float;
varying vec3 vColor; varying float vL;
void main(){
  float d = length(gl_PointCoord - 0.5);
  float a = smoothstep(0.5, 0.26, d);
  if (a <= 0.0) discard;
  vec3 c = vColor;
  float mx = max(max(c.r, c.g), c.b);
  c = mix(c, vec3(1.0, 0.58, 0.22) * mx, 0.45);
  gl_FragColor = vec4(c * vL, a * 0.92);
}`;

function useImageParticles(src: string, targetWidth: number, stepPx: number, depth: number, lumMin: number) {
  const [geo, setGeo] = useState<{ positions: Float32Array; colors: Float32Array; scales: Float32Array;
    seeds: Float32Array; starts: Float32Array; uvs: Float32Array; aspect: number } | null>(null);
  useEffect(() => {
    if (typeof document === "undefined") return;
    let cancelled = false;
    const img = new Image();
    img.crossOrigin = "anonymous";
    img.onload = () => {
      if (cancelled) return;
      const W = img.width, H = img.height;
      const cvs = document.createElement("canvas");
      cvs.width = W; cvs.height = H;
      const ctx = cvs.getContext("2d")!;
      ctx.drawImage(img, 0, 0);
      const data = ctx.getImageData(0, 0, W, H).data;
      const spread = targetWidth / W;
      const pos: number[] = [], col: number[] = [], scl: number[] = [], seed: number[] = [],
        start: number[] = [], uv: number[] = [];
      for (let y = 0; y < H; y += stepPx) {
        for (let x = 0; x < W; x += stepPx) {
          const i = (y * W + x) * 4;
          const r = data[i], g = data[i + 1], b = data[i + 2];
          const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
          if (lum < lumMin) continue;
          const jx = (Math.random() - 0.5) * stepPx * spread * 0.9;
          const jy = (Math.random() - 0.5) * stepPx * spread * 0.9;
          pos.push((x - W / 2) * spread + jx, -(y - H / 2) * spread + jy, (lum - 0.5) * depth);
          col.push(r / 255, g / 255, b / 255);
          scl.push(0.55 + lum * 1.1);
          seed.push(Math.random(), Math.random(), Math.random());
          uv.push(x / W, 1 - y / H);
          const th = Math.random() * Math.PI * 2, ph = Math.acos(2 * Math.random() - 1), rr = 4 + Math.random() * 3;
          start.push(Math.sin(ph) * Math.cos(th) * rr, Math.sin(ph) * Math.sin(th) * rr, (Math.random() - 0.5) * 3);
        }
      }
      setGeo({
        positions: new Float32Array(pos), colors: new Float32Array(col), scales: new Float32Array(scl),
        seeds: new Float32Array(seed), starts: new Float32Array(start), uvs: new Float32Array(uv), aspect: H / W,
      });
    };
    img.src = src;
    return () => { cancelled = true; };
  }, [src, targetWidth, stepPx, depth, lumMin]);
  return geo;
}

export default function ParticleImage({
  src = "/hero.png", targetWidth = 4.9, stepPx = 4, size = 2.3, depth = 1.4, lumMin = 0.09,
  fluidZ = 1.3, fluidXY = 0.22,
}: {
  src?: string; targetWidth?: number; stepPx?: number; size?: number; depth?: number; lumMin?: number;
  fluidZ?: number; fluidXY?: number;
}) {
  const mat = useRef<THREE.ShaderMaterial>(null);
  const geo = useImageParticles(src, targetWidth, stepPx, depth, lumMin);
  const mouse = useRef({ u: 0.5, v: 0.5, at: -999 });

  // 轨迹纹理：2D canvas 每帧衰减（拖尾）+ 画当前热点；CanvasTexture 上传给 shader
  const trail = useMemo(() => {
    if (typeof document === "undefined") return null;
    const c = document.createElement("canvas"); c.width = 256; c.height = 256;
    const ctx = c.getContext("2d")!; ctx.fillStyle = "#000"; ctx.fillRect(0, 0, 256, 256);
    const tex = new THREE.CanvasTexture(c); tex.minFilter = THREE.LinearFilter; tex.magFilter = THREE.LinearFilter;
    return { c, ctx, tex };
  }, []);

  const uniforms = useMemo(() => ({
    uTime: { value: 0 }, uSize: { value: size }, uProgress: { value: 0 },
    uTrail: { value: trail ? trail.tex : null }, uFluidZ: { value: fluidZ }, uFluidXY: { value: fluidXY },
  }), [size, fluidZ, fluidXY, trail]);

  useFrame((state, dt) => {
    if (mat.current) {
      if (!reduceMotion) {
        mat.current.uniforms.uTime.value += dt;
        mat.current.uniforms.uProgress.value = Math.min(1, mat.current.uniforms.uProgress.value + dt / 2.8);
      } else {
        mat.current.uniforms.uProgress.value = 1;
      }
    }
    if (!trail || reduceMotion) return;
    const { c, ctx, tex } = trail;
    ctx.globalCompositeOperation = "source-over";
    ctx.fillStyle = "rgba(0,0,0,0.05)"; ctx.fillRect(0, 0, c.width, c.height);   // 衰减=拖尾
    const now = performance.now() / 1000;
    let u: number, v: number;
    if (now - mouse.current.at < 1.4) {           // 有鼠标轨迹
      u = mouse.current.u; v = mouse.current.v;
    } else {                                       // idle → 隐形光点自发游走（琉璃）
      const t = state.clock.elapsedTime;
      u = 0.5 + 0.30 * Math.sin(t * 0.34) + 0.12 * Math.sin(t * 0.97);
      v = 0.5 + 0.30 * Math.cos(t * 0.29) + 0.12 * Math.cos(t * 0.83);
    }
    const cx = u * c.width, cy = (1 - v) * c.height, rad = c.width * 0.11;
    const grd = ctx.createRadialGradient(cx, cy, 0, cx, cy, rad);
    grd.addColorStop(0, "rgba(255,255,255,0.85)"); grd.addColorStop(1, "rgba(255,255,255,0)");
    ctx.fillStyle = grd; ctx.beginPath(); ctx.arc(cx, cy, rad, 0, Math.PI * 2); ctx.fill();
    tex.needsUpdate = true;
  });

  if (!geo) return null;
  const H = targetWidth * geo.aspect;
  return (
    <group>
      {/* 透明交互平面：拿鼠标在点阵上的 uv（喂轨迹纹理） */}
      <mesh
        onPointerMove={(e) => { if (e.uv) { mouse.current.u = e.uv.x; mouse.current.v = e.uv.y; mouse.current.at = performance.now() / 1000; } }}
        onPointerLeave={() => { mouse.current.at = -999; }}
      >
        <planeGeometry args={[targetWidth * 1.15, H * 1.15]} />
        <meshBasicMaterial transparent opacity={0} depthWrite={false} />
      </mesh>
      <points>
        <bufferGeometry>
          <bufferAttribute attach="attributes-position" args={[geo.positions, 3]} />
          <bufferAttribute attach="attributes-aColor" args={[geo.colors, 3]} />
          <bufferAttribute attach="attributes-aScale" args={[geo.scales, 1]} />
          <bufferAttribute attach="attributes-aSeed" args={[geo.seeds, 3]} />
          <bufferAttribute attach="attributes-aStart" args={[geo.starts, 3]} />
          <bufferAttribute attach="attributes-aUV" args={[geo.uvs, 2]} />
        </bufferGeometry>
        <shaderMaterial
          ref={mat} vertexShader={VERT} fragmentShader={FRAG} uniforms={uniforms}
          transparent depthWrite={false} blending={THREE.NormalBlending}
        />
      </points>
    </group>
  );
}
