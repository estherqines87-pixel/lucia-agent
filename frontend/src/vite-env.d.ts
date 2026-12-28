/// <reference types="vite/client" />

// 构建期由 vite define 注入（vite.config.ts）：版本号 + 构建时间戳，用于界面版本标记。
declare const __APP_VERSION__: string;
declare const __BUILD_TIME__: string;
// 公开演示版（npm run build:demo）：true = 打开即进演示工作台、不连任何后端；正常构建恒 false（相关分支压缩时折叠掉）
declare const __PUBLIC_DEMO__: boolean;
// 演示版顶部「预约演示」链接（构建变量 VITE_DEMO_BOOK_URL·默认占位地址）
declare const __DEMO_BOOK_URL__: string;

// 构建版本开关（私有化安全）：vite.config.ts 里 define 成字面量常量。'vendor'（默认/不设）= 完整版；'customer' = 剥离服
//   务方后台。
interface ImportMetaEnv {
  readonly VITE_EDITION: "customer";
}
interface ImportMeta {
  readonly env: ImportMetaEnv;
}
