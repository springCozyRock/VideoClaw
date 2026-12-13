# VideoClaw WebUI

使用 Node.js 20.9+。在本目录执行 `npm ci`，然后运行 `npm run dev`。打开 [本地页面](http://localhost:3000)。

- `app/` 提供工作流首页、设置、Sandbox 和三种 Pipeline 页面。
- `components/WorkflowPanel.tsx` 控制阶段切换和会话恢复。各阶段界面见 `components/stages/`。
- `next.config.ts` 将普通请求转发到本机 8000 端口。`lib/workflowApi.ts` 使用 `NEXT_PUBLIC_API_URL` 直连流式接口，默认指向 `http://127.0.0.1:8000`。

生产构建运行 `npm run build`，随后可用 `npm start` 启动。静态检查运行 `npm run lint`。
