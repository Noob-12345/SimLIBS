// 位移平台业务控制器：1:1 迁移自 turntable_control.cs + Form1.cs 的核心控制序列。
// 与原代码的差异仅为：裸 while(true) 改为响应 CancellationToken，
// YI 指令读取 Y 轴（修正原代码读 X 轴的笔误），脚本/回零线程可被 Stop() 抢占取消。
using System;
using System.Collections.Generic;
using System.Threading;

namespace SimLIBS.StageBridge
{
    public class TurntableController
    {
        /// <summary>平台移动 1mm 对应的脉冲数（原 _k = 10000）</summary>
        private const int PULSES_PER_MM = 10000;

        private readonly object _lock = new object();

        /// <summary>控制卡的编号</summary>
        private ushort _board_NO = 0;

        /// <summary>工作模式，1 表示开环脉冲</summary>

        private bool _initialized = false;
        private bool _limitsEnabled = true;

        // ---- 用户最近一次设置的速度/加速度（回零与标定结束后恢复） ----
        private float _lastXSpeed = 10f;
        private float _lastYSpeed = 10f;
        private float _lastXAcc = 30f;
        private float _lastYAcc = 30f;

        /// <summary>单轴寻限位最多分段数；每段 60mm，累计最大行程 240mm。</summary>
        private const int MAX_SEEK_SEGMENTS = 4;
        private const float SEEK_SEGMENT_MM = 60f;

        /// <summary>限位标定使用的安全低速（mm/s、mm/s²）。</summary>
        private const float CALIBRATION_VEL = 2.5f;
        private const float CALIBRATION_ACC = 8.0f;

        // ---- 限位标定状态 ----
        private Thread _calThread;
        private CancellationTokenSource _calCts;
        private volatile bool _calibrating;
        private volatile string _calibrationStage = string.Empty;
        private volatile string _calibrationError;
        private Dictionary<string, object> _calibratedLimits;

        // ---- 脚本执行状态 ----
        private Thread _scriptThread;
        private CancellationTokenSource _scriptCts;
        private volatile bool _scriptRunning;
        private volatile bool _scriptPaused;

        /// <summary>当前脚本展开后的绝对坐标步骤（续跑断点即 _resumeIndex）。</summary>
        private readonly List<ScriptStep> _scriptSteps = new List<ScriptStep>();
        private int _resumeIndex;

        /// <summary>单个脚本步骤：Home 或单轴绝对定位；相对指令在首次执行时解析为绝对目标。</summary>
        private class ScriptStep
        {
            public bool IsHome;
            public ushort Axis;
            public float Target;
            public bool IsRelative;
            public float Delta;
            public bool Resolved;

            public static ScriptStep Absolute(ushort axis, float target)
            {
                return new ScriptStep { Axis = axis, Target = target };
            }

            public static ScriptStep Relative(ushort axis, float delta)
            {
                return new ScriptStep { Axis = axis, IsRelative = true, Delta = delta };
            }

            public static ScriptStep Home(ushort axis)
            {
                return new ScriptStep { IsHome = true, Axis = axis };
            }
        }

        // ---- 回零执行状态 ----
        private Thread _homeThread;
        private CancellationTokenSource _homeCts;

        // ================= 换算与读取 =================

        private int ToPulses(float mm)
        {
            return (int)(mm * PULSES_PER_MM);
        }

        private float ToMm(long pulses)
        {
            int num = (int)pulses;               // 原代码先转 int 再除以 _k
            return (float)(num * 1.0 / PULSES_PER_MM);
        }

        /// <summary>读取轴的位置（毫米）</summary>
        public float ReadAxisPos(ushort axis)
        {
            return ToMm(Native9030.ReadAxisPos_9030(_board_NO, axis));
        }

        /// <summary>读取轴的状态</summary>
        public short ReadAxisState(ushort axis)
        {
            return Native9030.ReadAxisState_9030(_board_NO, axis);
        }

        /// <summary>读取IO口状态（索引 1-32）</summary>
        public short ReadIOBit(short ioIndex)
        {
            return Native9030.ReadIOBit_9030(_board_NO, ioIndex);
        }

        /// <summary>设置轴的加速度（mm/s2）</summary>
        private short SetAxisAcc(ushort axis, float acceleration)
        {
            return Native9030.SetAxisAcc_9030(_board_NO, axis, ToPulses(acceleration));
        }

        /// <summary>减速度（mm/s2）</summary>
        private short SetAxisDec(ushort axis, float acceleration)
        {
            return Native9030.SetAxisDec_9030(_board_NO, axis, ToPulses(acceleration));
        }

        /// <summary>stop 指令的减速度（mm/s2）</summary>
        private short SetAxisStopDec(ushort axis, float acceleration)
        {
            return Native9030.SetAxisStopDec_9030(_board_NO, axis, ToPulses(acceleration));
        }

        /// <summary>设置轴的速度（mm/s）</summary>
        private short SetAxisVel(ushort axis, float velocity)
        {
            return Native9030.SetAxisVel_9030(_board_NO, axis, ToPulses(velocity));
        }

        private static void SleepWithCancel(CancellationToken ct, int ms)
        {
            if (ct.IsCancellationRequested) ct.ThrowIfCancellationRequested();
            try { Thread.Sleep(ms); }
            catch (ThreadInterruptedException) { /* 忽略中断 */ }
            ct.ThrowIfCancellationRequested();
        }

        // ================= 初始化 / 退出（Form1.button1_Click） =================

        /// <summary>
        /// 初始化控制卡，严格按 Form1.cs button1_Click 顺序执行；
        /// InitCard_9030 失败时返回「9030初始化失败！」。
        /// </summary>
        public string Init()
        {
            lock (_lock)
            {
                short n = Native9030.InitCard_9030(0, 0, 0, 0, 0, 0);   // 初始化时已经设置卡的工作模式
                if (n != 0)
                {
                    return "9030初始化失败！";
                }
                _initialized = true;

                setAxisLim(0);    // 设置X轴限位
                setAxisLim(1);    // 设置Y轴限位
                Native9030.Home_9030(0, 0);   // 设置home点
                Native9030.Home_9030(0, 1);

                Native9030.SetAxisWorkMode_9030(0, 0, 1);   // 设工作模式
                Native9030.SetAxisWorkMode_9030(0, 1, 1);

                // 以下设定各轴加速度和速度,以mm/s2和mm/s为单位
                SetAxisAcc(0, 30);
                SetAxisStopDec(0, 30);
                SetAxisDec(0, 30);
                SetAxisVel(0, 10);

                SetAxisAcc(1, 30);
                SetAxisVel(1, 10);
                SetAxisStopDec(1, 30);
                SetAxisDec(1, 30);

                // 记住出厂参数，回零/标定结束后据此恢复
                _lastXSpeed = 10f;
                _lastYSpeed = 10f;
                _lastXAcc = 30f;
                _lastYAcc = 30f;

                return null;
            }
        }

        /// <summary>退出：先 Stop() 再 ExitCard_9030(0)</summary>
        public void Exit()
        {
            Stop();
            Native9030.ExitCard_9030(_board_NO);
            lock (_lock)
            {
                _scriptSteps.Clear();
                _resumeIndex = 0;
                _scriptPaused = false;
                _calibratedLimits = null;
                _calibrationStage = string.Empty;
                _calibrationError = null;
            }
            _calibrating = false;
            _initialized = false;
        }

        // ================= 限位（setAxisLim / CancelAxisLim，IO 参数与原代码完全一致） =================

        /// <summary>设置/取消双轴限位（IO 1/3/4/6 参数与原代码一致）</summary>
        public void SetLimits(bool enabled)
        {
            lock (_lock)
            {
                if (enabled)
                {
                    setAxisLim(0);
                    setAxisLim(1);
                }
                else
                {
                    CancelAxisLim(0);
                    CancelAxisLim(1);
                }
                _limitsEnabled = enabled;
            }
        }

        private void setAxisLim(ushort axis)
        {
            switch (axis)
            {
                case 0:
                    {
                        // 0表示低电平有效
                        Native9030.SetAxisIO_9030(0, 0, 1, 3, 1, 3);   // x正限位停止
                        Native9030.SetAxisIO_9030(0, 0, 3, 3, 1, 1);   // x负限位停止
                        break;
                    }
                case 1:
                    {
                        Native9030.SetAxisIO_9030(0, 1, 1, 3, 1, 6);   // Y正限位
                        Native9030.SetAxisIO_9030(0, 1, 3, 3, 1, 4);   // Y负限位
                        break;
                    }
            }
        }

        /// <summary>取消轴极限</summary>
        private void CancelAxisLim(ushort axis)
        {
            switch (axis)
            {
                case 0:
                    {
                        Native9030.SetAxisIO_9030(0, 0, 1, 0, 1, 3);   // x正限位停止
                        Native9030.SetAxisIO_9030(0, 0, 3, 0, 1, 1);   // x负限位停止
                        break;
                    }
                case 1:
                    {
                        Native9030.SetAxisIO_9030(0, 1, 1, 0, 1, 6);   // Y正限位
                        Native9030.SetAxisIO_9030(0, 1, 3, 0, 1, 4);   // Y负限位
                        break;
                    }
            }
        }

        // ================= 单轴移动（axisMove） =================

        /// <summary>设置单轴移动，目标位置单位毫米</summary>
        public void MoveAxis(ushort axis, float position)
        {
            ushort workMode = 1;   // 开环脉冲模式
            if (workMode == 1)
            {
                Native9030.SetAxisMotorOnOff_9030(_board_NO, axis, 0);
            }
            int target = ToPulses(position);
            Native9030.SetAxisPos_9030(_board_NO, axis, target);   // 设置目标位置
            Native9030.StartAxis_9030(_board_NO, axis);
        }

        /// <summary>轴同步运动，运动到指定位置才退出（轮询 20ms 并响应取消令牌）</summary>
        private void axisMoveSyn(ushort axis, float position, CancellationToken ct)
        {
            MoveAxis(axis, position);
            SleepWithCancel(ct, 500);
            float deadzone = 0.001f;   // 目标和实际位置差值小于该值说明已经到位
            while (true)
            {
                ct.ThrowIfCancellationRequested();
                if (ReadAxisState(axis) == 0)   // 轴到达位置
                {
                    break;
                }
                float pos = ReadAxisPos(axis);
                if (Math.Abs(pos - position) < deadzone)
                {
                    break;
                }
                SleepWithCancel(ct, 20);
            }
        }

        // ================= 回零命令（后台顺序执行，避免两个裸线程抢 DLL） =================

        /// <summary>
        /// 回零位：x / y / both，在后台线程顺序执行 GoHomeX()/GoHomeY()，
        /// 可被 Stop() 取消；正在回零时返回错误。
        /// </summary>
        public string Home(string axis)
        {
            lock (_lock)
            {
                if (_homeThread != null && _homeThread.IsAlive)
                {
                    return "回零正在执行，请稍候再试";
                }
                _homeCts = new CancellationTokenSource();
                CancellationToken ct = _homeCts.Token;
                _homeThread = new Thread(() =>
                {
                    try
                    {
                        if (axis == "x" || axis == "both")
                        {
                            GoHomeX(ct);
                        }
                        if ((axis == "y" || axis == "both") && !ct.IsCancellationRequested)
                        {
                            GoHomeY(ct);
                        }
                    }
                    catch (OperationCanceledException)
                    {
                        // 回零被 Stop() 取消：正常结束
                    }
                });
                _homeThread.IsBackground = true;
                _homeThread.Start();
                return null;
            }
        }

        // ================= 回零（GoHomeX / GoHomeY） =================

        /// <summary>
        /// X轴回零点，回到负极限点；停止时 finally 保证恢复限位，
        /// 不会遗留「已取消限位」状态。
        /// </summary>
        public void GoHomeX(CancellationToken ct)
        {
            HomeAxis(0, ct);
        }

        /// <summary>Y轴回零点，回到负极限点；停止时 finally 保证恢复限位</summary>
        public void GoHomeY(CancellationToken ct)
        {
            HomeAxis(1, ct);
        }

        /// <summary>
        /// 多段寻零：每段 -60mm，最多 4 段（累计 240mm）；只有真正触发物理负限位
        /// （X: IO1==1 或 state==-8；Y: IO4==1 或 state==-8）才建立 0 点，
        /// 否则继续追加 -60mm，避免断电重启后停在半路被误设为零点。
        /// 结束后恢复限位保护与用户最近一次设置的速度/加速度。
        /// </summary>
        private void HomeAxis(ushort axis, CancellationToken ct)
        {
            float userSpeed = axis == 0 ? _lastXSpeed : _lastYSpeed;
            float userAcc = axis == 0 ? _lastXAcc : _lastYAcc;
            float hitPos;
            try
            {
                SetAxisAcc(axis, 10);
                SetAxisDec(axis, 10);
                SetAxisVel(axis, 5);
                setAxisLim(axis);

                if (!SeekNegativeLimit(axis, SEEK_SEGMENT_MM, ct, out hitPos))
                {
                    string name = axis == 0 ? "X" : "Y";
                    throw new InvalidOperationException(
                        "未检测到 " + name + " 轴负限位开关，请检查开关接线");
                }

                // 取消限位，往正方向走 1 毫米脱离开关，再重新设零
                CancelAxisLim(axis);
                SleepWithCancel(ct, 500);
                Native9030.Home_9030(_board_NO, axis);
                MoveAxis(axis, 1);
                WaitAxisStop(axis, ct);
                setAxisLim(axis);
                Native9030.Home_9030(_board_NO, axis);   // 设当前位置为0
            }
            finally
            {
                // 无论正常结束还是被取消，都恢复限位保护与用户参数
                setAxisLim(axis);
                if (userAcc > 0)
                {
                    SetAxisAcc(axis, userAcc);
                    SetAxisDec(axis, userAcc);
                }
                if (userSpeed > 0)
                {
                    SetAxisVel(axis, userSpeed);
                }
            }
        }

        /// <summary>等待轴停稳（state 不再为 1 表示运动中）。</summary>
        private void WaitAxisStop(ushort axis, CancellationToken ct)
        {
            SleepWithCancel(ct, 300);
            while (true)
            {
                ct.ThrowIfCancellationRequested();
                if (ReadAxisState(axis) != 1)
                {
                    return;
                }
                SleepWithCancel(ct, 50);
            }
        }

        /// <summary>
        /// 向负方向多段寻找物理负限位。每段走 segment 毫米；本段未触发则从
        /// 当前实际位置继续追加，最多 MAX_SEEK_SEGMENTS 段。
        /// 返回是否真正触发（X: IO1==1 或 state==-8；Y: IO4==1 或 state==-8）。
        /// </summary>
        private bool SeekNegativeLimit(ushort axis, float segment, CancellationToken ct, out float hitPos)
        {
            short ioIndex = axis == 0 ? (short)1 : (short)4;
            float target = ReadAxisPos(axis);
            for (int i = 0; i < MAX_SEEK_SEGMENTS; i++)
            {
                ct.ThrowIfCancellationRequested();
                target -= segment;
                MoveAxis(axis, target);
                SleepWithCancel(ct, 500);
                while (true)
                {
                    ct.ThrowIfCancellationRequested();
                    short state = ReadAxisState(axis);
                    short io = ReadIOBit(ioIndex);
                    if (io == 1 || state == -8)
                    {
                        hitPos = ReadAxisPos(axis);
                        return true;
                    }
                    if (state != 1)
                    {
                        break;   // 本段走完但未触发物理限位
                    }
                    SleepWithCancel(ct, 50);
                }
                target = ReadAxisPos(axis);
            }
            hitPos = ReadAxisPos(axis);
            return false;
        }

        /// <summary>
        /// 向正方向多段寻找物理正限位。只有 IO 触发才算命中
        /// （X: IO3==1；Y: IO6==1），走满最大行程仍未触发则返回 false。
        /// </summary>
        private bool SeekPositiveLimit(ushort axis, float segment, CancellationToken ct, out float hitPos)
        {
            short ioIndex = axis == 0 ? (short)3 : (short)6;
            float target = ReadAxisPos(axis);
            for (int i = 0; i < MAX_SEEK_SEGMENTS; i++)
            {
                ct.ThrowIfCancellationRequested();
                target += segment;
                MoveAxis(axis, target);
                SleepWithCancel(ct, 500);
                while (true)
                {
                    ct.ThrowIfCancellationRequested();
                    short state = ReadAxisState(axis);
                    short io = ReadIOBit(ioIndex);
                    if (io == 1)
                    {
                        hitPos = ReadAxisPos(axis);
                        return true;
                    }
                    if (state != 1)
                    {
                        break;   // 本段走完但正限位开关未触发
                    }
                    SleepWithCancel(ct, 50);
                }
                target = ReadAxisPos(axis);
            }
            hitPos = ReadAxisPos(axis);
            return false;
        }

        // ================= 脚本执行（Exec / codeWorker） =================

        /// <summary>
        /// 在后台线程执行指令集；正在运行时返回
        /// 「程序正在执行，请终止程序后再执行」，不阻塞调用方。
        /// </summary>
        public string ExecScript(string[] codes)
        {
            lock (_lock)
            {
                if (_scriptRunning)
                {
                    return "程序正在执行，请终止程序后再执行";
                }
                // 新脚本重置旧的暂停断点
                _scriptSteps.Clear();
                _resumeIndex = 0;
                _scriptPaused = false;
                ParseSteps(codes);
                _scriptCts = new CancellationTokenSource();
                _scriptThread = new Thread(() => codeWorker(_scriptCts.Token));
                _scriptThread.IsBackground = true;
                _scriptRunning = true;
                _scriptThread.Start();
                return null;
            }
        }

        /// <summary>
        /// 把脚本展开为按顺序执行的绝对坐标步骤。
        /// G,xTarget,yStep,count 在启动时捕获初始 xstart/ystart 并展开为 count*4 步，
        /// 这样弓形扫描中途停止再继续也不会偏移网格起点。
        /// XI/YI 在执行到该步时才计算绝对目标（见 codeWorker），中途取消可保留已算目标。
        /// </summary>
        private void ParseSteps(string[] codes)
        {
            if (codes == null) return;
            foreach (string raw in codes)
            {
                if (raw == null) continue;
                string[] ps = raw.Split(',');
                string name = ps[0].Trim().ToUpperInvariant();
                switch (name)
                {
                    case "G":
                        {
                            float xTarget, yStep;
                            int count;
                            if (!TryParseFloat(ps, 1, out xTarget) ||
                                !TryParseFloat(ps, 2, out yStep) ||
                                !TryParseInt(ps, 3, out count)) break;
                            float xstart = ReadAxisPos(0);
                            float curY = ReadAxisPos(1);
                            for (int j = 0; j < count; j++)
                            {
                                _scriptSteps.Add(ScriptStep.Absolute(0, xstart + xTarget));
                                curY += yStep;
                                _scriptSteps.Add(ScriptStep.Absolute(1, curY));
                                _scriptSteps.Add(ScriptStep.Absolute(0, xstart));
                                curY += yStep;
                                _scriptSteps.Add(ScriptStep.Absolute(1, curY));
                            }
                            break;
                        }
                    case "HOMEX":
                        _scriptSteps.Add(ScriptStep.Home(0));
                        break;
                    case "HOMEY":
                        _scriptSteps.Add(ScriptStep.Home(1));
                        break;
                    case "X":
                        {
                            float target;
                            if (TryParseFloat(ps, 1, out target))
                                _scriptSteps.Add(ScriptStep.Absolute(0, target));
                            break;
                        }
                    case "XI":
                        {
                            float delta;
                            if (TryParseFloat(ps, 1, out delta))
                                _scriptSteps.Add(ScriptStep.Relative(0, delta));
                            break;
                        }
                    case "Y":
                        {
                            float target;
                            if (TryParseFloat(ps, 1, out target))
                                _scriptSteps.Add(ScriptStep.Absolute(1, target));
                            break;
                        }
                    case "YI":
                        {
                            float delta;
                            if (TryParseFloat(ps, 1, out delta))
                                _scriptSteps.Add(ScriptStep.Relative(1, delta));
                            break;
                        }
                }
            }
        }

        private static bool TryParseFloat(string[] ps, int index, out float value)
        {
            value = 0;
            if (ps == null || index >= ps.Length) return false;
            return float.TryParse(ps[index].Trim(), out value);
        }

        private static bool TryParseInt(string[] ps, int index, out int value)
        {
            value = 0;
            if (ps == null || index >= ps.Length) return false;
            return int.TryParse(ps[index].Trim(), out value);
        }

        /// <summary>
        /// 继续执行上次被停止的脚本：从 _resumeIndex 起执行剩余步骤。
        /// 正在执行、无断点或已无剩余步骤时返回中文错误信息。
        /// </summary>
        public string ResumeScript()
        {
            lock (_lock)
            {
                if (_scriptRunning)
                {
                    return "程序正在执行，请勿重复启动";
                }
                if (!_scriptPaused || _scriptSteps.Count == 0 || _resumeIndex >= _scriptSteps.Count)
                {
                    return "当前没有可继续运行的已中断程序";
                }
                _scriptPaused = false;
                _scriptRunning = true;
                _scriptCts = new CancellationTokenSource();
                _scriptThread = new Thread(() => codeWorker(_scriptCts.Token));
                _scriptThread.IsBackground = true;
                _scriptThread.Start();
                return null;
            }
        }

        private void codeWorker(CancellationToken ct)
        {
            bool interrupted = false;
            try
            {
                while (_resumeIndex < _scriptSteps.Count)
                {
                    ct.ThrowIfCancellationRequested();
                    ScriptStep step = _scriptSteps[_resumeIndex];
                    if (step.IsHome)
                    {
                        if (step.Axis == 0) GoHomeX(ct); else GoHomeY(ct);
                    }
                    else
                    {
                        if (step.IsRelative && !step.Resolved)
                        {
                            // 相对指令：执行该步时计算并记录绝对目标，续跑时沿同一目标走
                            step.Target = ReadAxisPos(step.Axis) + step.Delta;
                            step.Resolved = true;
                        }
                        axisMoveSyn(step.Axis, step.Target, ct);
                    }
                    _resumeIndex++;
                }
            }
            catch (OperationCanceledException)
            {
                // 脚本被 Stop() 取消：保留剩余步骤，等待 ResumeScript()
                interrupted = true;
            }
            catch (Exception)
            {
                // 硬件异常同样保留断点，避免已完成的步骤被重跑
                interrupted = true;
            }
            finally
            {
                lock (_lock)
                {
                    // 断点与运行标志一起更新，避免新脚本在清理过程中启动
                    if (interrupted && _resumeIndex < _scriptSteps.Count)
                    {
                        _scriptPaused = true;
                    }
                    else
                    {
                        _scriptSteps.Clear();
                        _resumeIndex = 0;
                        _scriptPaused = false;
                    }
                    _scriptRunning = false;
                }
            }
        }

        /// <summary>双轴同时定位：两次 MoveAxis 均为非阻塞硬件启动。</summary>
        public void MoveXY(float x, float y)
        {
            MoveAxis(0, x);
            MoveAxis(1, y);
        }

        // ================= 低速行程与限位标定（仅手动触发） =================

        /// <summary>
        /// 手动触发低速行程与限位标定：只在显式调用时执行，Init() 绝不自动触发。
        /// 后台线程运行，可用 Stop() 立即取消并 AbortAxis 刹停。
        /// </summary>
        public string CalibrateLimits()
        {
            lock (_lock)
            {
                if (!_initialized)
                {
                    return "平台未初始化，请先初始化";
                }
                if (_calibrating || (_calThread != null && _calThread.IsAlive))
                {
                    return "限位标定正在执行，请稍候再试";
                }
                if (_homeThread != null && _homeThread.IsAlive)
                {
                    return "回零正在执行，请稍候再标定";
                }
                if (_scriptRunning)
                {
                    return "任务脚本正在执行，请先终止程序再标定";
                }
                _calibrationError = null;
                _calibrationStage = "正在开启硬件限位并切换低速...";
                _calibrating = true;
                _calCts = new CancellationTokenSource();
                CancellationToken ct = _calCts.Token;
                _calThread = new Thread(() => CalibrationWorker(ct));
                _calThread.IsBackground = true;
                _calThread.Start();
                return null;
            }
        }

        private void CalibrationWorker(CancellationToken ct)
        {
            float userXSpeed = _lastXSpeed, userYSpeed = _lastYSpeed;
            float userXAcc = _lastXAcc, userYAcc = _lastYAcc;
            try
            {
                _calibrationStage = "正在开启硬件限位并切换低速...";
                SetLimits(true);
                SetAxisAcc(0, CALIBRATION_ACC);
                SetAxisDec(0, CALIBRATION_ACC);
                SetAxisVel(0, CALIBRATION_VEL);
                SetAxisAcc(1, CALIBRATION_ACC);
                SetAxisDec(1, CALIBRATION_ACC);
                SetAxisVel(1, CALIBRATION_VEL);
                SleepWithCancel(ct, 300);

                // ---- X 轴：低速找负限位建立 0 点，再测正限位行程 ----
                _calibrationStage = "正在低速寻找 X 轴负限位 (0 mm)...";
                float hitX;
                if (!SeekNegativeLimit(0, SEEK_SEGMENT_MM, ct, out hitX))
                {
                    _calibrationError = "未检测到 X 轴负限位开关，请检查开关接线";
                    _calibrationStage = "标定中止";
                    return;
                }
                CancelAxisLim(0);
                SleepWithCancel(ct, 500);
                Native9030.Home_9030(_board_NO, 0);
                MoveAxis(0, 1);
                WaitAxisStop(0, ct);
                setAxisLim(0);
                Native9030.Home_9030(_board_NO, 0);

                _calibrationStage = "正在低速测量 X 轴正限位行程...";
                float rawXMax;
                if (!SeekPositiveLimit(0, SEEK_SEGMENT_MM, ct, out rawXMax))
                {
                    _calibrationError = "未检测到 X 轴正限位开关，已安全中止";
                    _calibrationStage = "标定中止";
                    return;
                }
                CancelAxisLim(0);
                MoveAxis(0, Math.Max(0f, rawXMax - 1f));
                WaitAxisStop(0, ct);
                setAxisLim(0);
                float xMax = Math.Max(0f, (float)Math.Round(rawXMax - 1.0f, 1));

                // ---- Y 轴：完全对称 ----
                _calibrationStage = "正在低速寻找 Y 轴负限位 (0 mm)...";
                float hitY;
                if (!SeekNegativeLimit(1, SEEK_SEGMENT_MM, ct, out hitY))
                {
                    _calibrationError = "未检测到 Y 轴负限位开关，请检查开关接线";
                    _calibrationStage = "标定中止";
                    return;
                }
                CancelAxisLim(1);
                SleepWithCancel(ct, 500);
                Native9030.Home_9030(_board_NO, 1);
                MoveAxis(1, 1);
                WaitAxisStop(1, ct);
                setAxisLim(1);
                Native9030.Home_9030(_board_NO, 1);

                _calibrationStage = "正在低速测量 Y 轴正限位行程...";
                float rawYMax;
                if (!SeekPositiveLimit(1, SEEK_SEGMENT_MM, ct, out rawYMax))
                {
                    _calibrationError = "未检测到 Y 轴正限位开关，已安全中止";
                    _calibrationStage = "标定中止";
                    return;
                }
                CancelAxisLim(1);
                MoveAxis(1, Math.Max(0f, rawYMax - 1f));
                WaitAxisStop(1, ct);
                setAxisLim(1);
                float yMax = Math.Max(0f, (float)Math.Round(rawYMax - 1.0f, 1));

                _calibratedLimits = new Dictionary<string, object>
                {
                    { "x_min", 0f },
                    { "x_max", xMax },
                    { "y_min", 0f },
                    { "y_max", yMax },
                    { "calibrated", true },
                };
                _calibrationStage = "标定完成";
            }
            catch (OperationCanceledException)
            {
                _calibrationError = "标定已被停止";
                _calibrationStage = "标定已中止";
            }
            catch (Exception ex)
            {
                _calibrationError = "标定失败：" + ex.Message;
                _calibrationStage = "标定已中止";
            }
            finally
            {
                try
                {
                    setAxisLim(0);
                    setAxisLim(1);
                    if (userXAcc > 0)
                    {
                        SetAxisAcc(0, userXAcc);
                        SetAxisDec(0, userXAcc);
                    }
                    if (userYAcc > 0)
                    {
                        SetAxisAcc(1, userYAcc);
                        SetAxisDec(1, userYAcc);
                    }
                    if (userXSpeed > 0) SetAxisVel(0, userXSpeed);
                    if (userYSpeed > 0) SetAxisVel(1, userYSpeed);
                }
                catch (Exception) { /* 停机阶段忽略硬件异常 */ }
                _calibrating = false;
            }
        }

        // ================= 停止 / 状态 / 参数 =================

        /// <summary>
        /// 停止：立刻取消正在执行的任务并双轴 AbortAxis_9030，
        /// 不被长耗时脚本阻塞。
        /// </summary>
        public void Stop()
        {
            lock (_lock)
            {
                if (_scriptCts != null)
                {
                    try { _scriptCts.Cancel(); }
                    catch (ObjectDisposedException) { /* 已释放 */ }
                }
                if (_homeCts != null)
                {
                    try { _homeCts.Cancel(); }
                    catch (ObjectDisposedException) { /* 已释放 */ }
                }
                if (_calCts != null)
                {
                    try { _calCts.Cancel(); }
                    catch (ObjectDisposedException) { /* 已释放 */ }
                }
            }
            Native9030.AbortAxis_9030(0, 0);
            Native9030.AbortAxis_9030(0, 1);
        }

        /// <summary>读取状态快照（位置/状态/IO1~6/脚本运行/限位）</summary>
        public Dictionary<string, object> ReadStatus()
        {
            var ioBits = new List<object>();
            for (short i = 1; i <= 6; i++)
            {
                ioBits.Add(ReadIOBit(i));
            }
            bool scriptRunning, scriptPaused;
            int scriptStep, scriptTotal;
            bool calibrating;
            string calibrationStage, calibrationError;
            Dictionary<string, object> calibratedLimits;
            lock (_lock)
            {
                // 脚本步骤列表会被执行线程改写，计数需在锁内读取
                scriptRunning = _scriptRunning;
                scriptPaused = _scriptPaused;
                scriptStep = _resumeIndex;
                scriptTotal = _scriptSteps.Count;
                calibrating = _calibrating;
                calibrationStage = _calibrationStage;
                calibrationError = _calibrationError;
                calibratedLimits = _calibratedLimits;
            }
            return new Dictionary<string, object>
            {
                { "initialized", _initialized },
                { "x_pos", ReadAxisPos(0) },
                { "y_pos", ReadAxisPos(1) },
                { "x_state", ReadAxisState(0) },
                { "y_state", ReadAxisState(1) },
                { "io_bits", ioBits },
                { "script_running", scriptRunning },
                { "script_paused", scriptPaused },
                { "script_step", scriptStep },
                { "script_total", scriptTotal },
                { "calibrating", calibrating },
                { "calibration_stage", calibrationStage },
                { "calibration_error", calibrationError },
                { "calibrated_limits", calibratedLimits },
                { "limits_enabled", _limitsEnabled },
            };
        }

        /// <summary>设置参数（btnSetparam_Click）：下发 X/Y 的 Acc/Dec/Vel</summary>
        public void SetParams(float xSpeed, float ySpeed, float xAcc, float yAcc)
        {
            lock (_lock)
            {
                // 记录用户参数，回零/标定结束后据此恢复
                if (xSpeed > 0) _lastXSpeed = xSpeed;
                if (ySpeed > 0) _lastYSpeed = ySpeed;
                if (xAcc > 0) _lastXAcc = xAcc;
                if (yAcc > 0) _lastYAcc = yAcc;

                SetAxisAcc(0, xAcc);
                SetAxisDec(0, xAcc);
                SetAxisVel(0, xSpeed);

                SetAxisAcc(1, yAcc);
                SetAxisDec(1, yAcc);
                SetAxisVel(1, ySpeed);
            }
        }

        /// <summary>清零（btnX0_Click / btnY0_Click）：调用 Home_9030</summary>
        public void ZeroAxis(ushort axis)
        {
            Native9030.Home_9030(_board_NO, axis);
        }
    }
}
