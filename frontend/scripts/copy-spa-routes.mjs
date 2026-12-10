// Vercel などの静的配信で /qa を直接開いても 404 にならないよう、
// ビルド後に dist/index.html を dist/qa/index.html にも置く（12/9）。
// 画面の切り替えは App.tsx が URL（/qa や ?mode=qa）を見て行う。
import { copyFileSync, mkdirSync } from "node:fs";

const routes = ["qa"];
for (const r of routes) {
  mkdirSync(`dist/${r}`, { recursive: true });
  copyFileSync("dist/index.html", `dist/${r}/index.html`);
}
console.log(`SPA routes copied: ${routes.join(", ")}`);
