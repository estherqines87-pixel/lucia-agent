import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import pkg from './package.json'
import { rmSync } from 'node:fs'
import { resolve } from 'node:path'

// 构建时间（UTC+8·吉隆坡/马来西亚时区，YYYY-MM-DD HH:mm）——注进前端做「版本标记」。
const buildTime = new Date(Date.now() + 8 * 3600 * 1000).toISOString().slice(0, 16).replace('T', ' ')

// 构建版本开关（私有化安全）：'customer' | 'vendor'。不设 / 任意非 'customer' 值 → 归一为 'vendor'（默认=保持现状，服务
//   方后台功能完整、产物不变）。仅显式 VITE_EDITION=customer → 剥离服务方后台（VendorDashboard + /api/vendor + 厂商
//   i18n）。显式 define 成字面量字符串常量 → 死分支在 minify 阶段被折叠清除（tree-shake），而非运行时判定。公开演示版（
//   官网 demo 子域）：VITE_PUBLIC_DEMO=1（npm run build:demo）→ 打开即进装满演示数据的工作台，不注册不登录、绝不向任何
//   后端发请求；产物输出到 dist-demo/。只认字面量 "1"，其余一律当没开（正常构建产物逐字节不变）。开着时强制按客户版剥离
//   + 后端地址强制为空。
const publicDemo = process.env.VITE_PUBLIC_DEMO === '1'
// 演示版顶部「预约演示」链接：构建变量 VITE_DEMO_BOOK_URL，只收 http(s)；没给 / 不合规 = 占位地址（不写死真实域名）
const demoBookUrl = /^https?:\/\/[^\s"'<>]+$/.test(process.env.VITE_DEMO_BOOK_URL || '')
  ? String(process.env.VITE_DEMO_BOOK_URL) : 'https://example.com'
const edition = 'customer'

// 公开演示版的 index.html 多一条内容安全策略（浏览器层面再兜一道：脚本只许同源、请求只许同源 / data: / blob:，
// 外站图片 / 字体 / 接口一律不加载）。只在演示版构建时挂（dev 下 Vite 有内联脚本，不挂）。
function publicDemoHtml() {
  const csp = [
    "default-src 'self'", "script-src 'self'", "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:", "media-src 'self' data: blob:", "font-src 'self' data:",
    "connect-src 'self' data: blob:", "worker-src 'self' blob:", "object-src 'none'",
    "base-uri 'self'", "form-action 'none'",
  ].join('; ')
  let outDir = ''
  return {
    name: 'lucia-public-demo-html',
    apply: 'build' as const,
    configResolved(cfg: { root: string; build: { outDir: string } }) { outDir = resolve(cfg.root, cfg.build.outDir) },
    transformIndexHtml(html: string) {
      const anchor = '<meta charset="UTF-8" />'
      if (!html.includes(anchor)) throw new Error('公开演示版：index.html 里找不到 charset 那一行，内容安全策略没加上')
      return html.replace(anchor, `${anchor}\n    <meta http-equiv="Content-Security-Policy" content="${csp}" />`)
    },
    // public/intro/ 是 重设计的开场原型页（内部页面）——演示版产物里不留
    closeBundle() { if (outDir) rmSync(resolve(outDir, 'intro'), { recursive: true, force: true }) },
  }
}

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), ...(publicDemo ? [publicDemoHtml()] : [])],
  // 相对路径：Electron 用 file:// 加载本地 dist 时 assets 才找得到；网页端(单页 SPA)同样兼容。
  base: "./",
  define: {
    __APP_VERSION__: JSON.stringify(pkg.version),
    __BUILD_TIME__: JSON.stringify(buildTime),
    // 归一后的构建版本常量（默认 'vendor'）。客户版 = 'customer' 时厂商分支静态判死。
    'import.meta.env.VITE_EDITION': JSON.stringify(edition),
    // 公开演示版常量（字面量 true / false）：关着时 `if (__PUBLIC_DEMO__) {…}` / `__PUBLIC_DEMO__ ? 演示 : 原样` 在压缩阶段整段折叠掉
    __PUBLIC_DEMO__: JSON.stringify(publicDemo),
    __DEMO_BOOK_URL__: JSON.stringify(demoBookUrl),
    // 演示版后端地址强制为空（不管 .env.production / .env.local 里写了什么）
    ...(publicDemo ? { 'import.meta.env.VITE_API_BASE': JSON.stringify('') } : {}),
  },
  // 演示版产物单独放 dist-demo/（不覆盖正常构建的 dist/）
  ...(publicDemo ? { build: { outDir: 'dist-demo' } } : {}),
})
