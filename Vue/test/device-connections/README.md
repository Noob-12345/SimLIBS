 # 联合工作台设备连接面板 · 测试 fixture

 run-check.cmd 构建测试入口并用 Edge 无头运行 ?check=1 自检，
 结果写入页面左下角 #device-conn-result（SELF-CHECK PASS 即通过）。

 - 全部网络请求被拦截为合成数据：不访问外部、不连接设备、不启动采样硬件。
 - 覆盖：胶囊点击就地打开锚定面板（不切路由、不发运动/采集请求）、Esc/外部点击关闭并归还焦点、
   光谱设备按型号+序列号选择、查询/检测/连接/释放走真实端点路径、
   能量计无“连接”按钮（连接即监控）、位移平台联合采集中禁用连接/退出、
   紧凑头部门禁（重新连接/断开连接/重检/去修复隐藏）、遮罩去重与去修复直达面板。
 - 产物输出到 Vue/test-dist/device-connections（已 gitignore），手工预览：
   npx vite preview --outDir test-dist/device-connections 后打开
   http://127.0.0.1:4173/test/device-connections/index.html?check=1。
