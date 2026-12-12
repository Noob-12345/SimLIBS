# 单仪器交互预览与后端验证

本目录只保存检查方法与请求核对约定，不新增采集服务，也不修改生产代码。
预览入口在 Vue/test/workbench-responsive/，使用 Vite 挂载真实 App.vue 与真实 ExperimentPage，并拦截全部网络请求。

## 启动

cd D:/orca/SimLIBS/ExpIntegration/Vue
npm run dev

打开：

- 实验总览：http://localhost:1420/test/workbench-responsive/?view=hub
- 光谱仪独立页：http://localhost:1420/test/workbench-responsive/?view=spectrometer
- 能量计独立页：http://localhost:1420/test/workbench-responsive/?view=energymeter
- 位移平台独立页：http://localhost:1420/test/workbench-responsive/?view=stage
- 联合工作台：http://localhost:1420/test/workbench-responsive/?view=workbench
- 夜间离线：http://localhost:1420/test/workbench-responsive/?view=spectrometer&theme=night&offline=1

未指定 view 时保持原默认：自动点击「进入联合实验工作台」。

## 检查步骤

1. 从总览点击对应仪器卡，确认进入独立页且页头有「返回实验总览」「连接与诊断」「进入联合工作台」。
2. 在光谱仪页执行采集/暂停恢复/停止/暗谱/送入光谱浏览；在能量计页执行开始/暂停恢复/停止/清零；在位移页执行移动/停止。
3. 每次操作前执行 window.__WORKBENCH_FIXTURE__.clearRequests()，操作后用 getRequests(pattern) 核对：
   - 光谱仪操作只允许 /spectrometer/(measure|stop|dark|send-to-browser) 等路径；
   - 能量计操作只允许 /energymeter/(start|pause|stop|clear) 等路径；
   - 位移操作只允许 /experiment/(move_xy|stop) 等路径；
   - 不应出现其他仪器的 start/stop/move/measure 命令。
4. 切回总览再进入联合工作台，确认已有实时数据不丢失、停止仍可达；切回独立页确认不重复 connect、不重置已编辑参数。
5. offline=1 时确认设备显示真实未连接状态，本地参数仍可修改，实际下发按钮保持能力检查/禁用。

## 后端针对性测试

cd D:/orca/SimLIBS/ExpIntegration/Vue/backend
E:/Anaconda/envs/simLIBS/python.exe -m unittest tests.test_experiment_instrument_controls -v

该测试用 Mock 管理器验证 server.py 路由：单设备命令只调用对应管理器，SSE 事件形状与 server.py 一致；不启动真实设备。
