// 位移平台业务控制器：1:1 迁移自 turntable_control.cs + Form1.cs 的核心控制序列。
// 与原代码的差异仅为：裸 while(true) 改为响应 CancellationToken，
// YI 指令读取 Y 轴（修正原代码读 X 轴的笔误），脚本/回零线程可被 Stop() 抢占取消。
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Threading;

namespace SimLIBS.StageBridge
{
    public class TurntableController
    {
        /// <summary>平台移动 1mm 对应的脉冲数（原 _k = 10000）</summary>
        private const int PULSES_PER_MM = 10000;

        // 可从状态锁进入 DLL 锁。持 DLL 锁期间绝不获取状态锁、等待线程或休眠。
        private readonly object _dllLock = new object();
        private readonly object _lock = new object();

        /// <summary>控制卡的编号</summary>
        private ushort _board_NO = 0;

        /// <summary>工作模式，1 表示开环脉冲</summary>

        private volatile bool _initialized = false;
        private bool _limitsEnabled = true;

        // ---- 用户最近一次设置的速度/加速度（回零与标定结束后恢复） ----
        private float _lastXSpeed = 10f;
        private float _lastYSpeed = 10f;
        private float _lastXAcc = 30f;
        private float _lastYAcc = 30f;

        // ---- 实时软限位（40mm 默认安全软限位 + 20ms 看门狗） ----
        private bool _softLimitsEnabled = true;
        private float? _softXMin = 0f;
        private float? _softXMax = 40f;
        private float? _softYMin = 0f;
        private float? _softYMax = 40f;
        private volatile bool _softLimitTripped = false;
        private volatile string _softLimitMessage = null;
        private float _targetX = 0f;
        private float _targetY = 0f;
        private Thread _softLimitGuardThread;

        /// <summary>回零单轴最大安全探测预算（mm），防止限位开关失效时盲推超限。</summary>
        private const float HOME_SEEK_BUDGET_MM = 80f;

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
        private volatile string _scriptError;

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
        private string _homeError;
        private bool _homeCompleted;
        /// <summary>回零进行中标志（持锁同步置位，消除线程启动微窗口竞态）。</summary>
        private volatile bool _homing = false;
        /// <summary>回零诊断记录：动作前后原始轴状态/IO/位置/耗时/启动相关驱动返回值，供现场诊断。</summary>
        private volatile string _homeDiag = null;
        /// <summary>最近一次 AbortAxis/AbortBoth 的时间戳（Stopwatch ticks），用于等待停止收敛。</summary>
        private long _lastAbortTick = 0;
        /// <summary>回零嵌套深度（脚本内 HOMEX/HOMEY 也算回零），供软限位看门狗豁免。</summary>
        private int _homingDepth = 0;
        // ---- 软限位看门狗上次位置（float?，用于漂移判定的基线） ----
        private float? _guardPrevX;
        private float? _guardPrevY;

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
            lock (_dllLock) return ToMm(Native9030.ReadAxisPos_9030(_board_NO, axis));
        }

        /// <summary>读取轴的状态</summary>
        public short ReadAxisState(ushort axis)
        {
            lock (_dllLock) return Native9030.ReadAxisState_9030(_board_NO, axis);
        }

        /// <summary>读取IO口状态（索引 1-32）</summary>
        public short ReadIOBit(short ioIndex)
        {
            lock (_dllLock) return Native9030.ReadIOBit_9030(_board_NO, ioIndex);
        }

        /// <summary>设置轴的加速度（mm/s2）</summary>
        private short SetAxisAcc(ushort axis, float acceleration)
        {
            lock (_dllLock) return Native9030.SetAxisAcc_9030(_board_NO, axis, ToPulses(acceleration));
        }

        /// <summary>减速度（mm/s2）</summary>
        private short SetAxisDec(ushort axis, float acceleration)
        {
            lock (_dllLock) return Native9030.SetAxisDec_9030(_board_NO, axis, ToPulses(acceleration));
        }

        /// <summary>stop 指令的减速度（mm/s2）</summary>
        private short SetAxisStopDec(ushort axis, float acceleration)
        {
            lock (_dllLock) return Native9030.SetAxisStopDec_9030(_board_NO, axis, ToPulses(acceleration));
        }

        /// <summary>设置轴的速度（mm/s）</summary>
        private short SetAxisVel(ushort axis, float velocity)
        {
            lock (_dllLock) return Native9030.SetAxisVel_9030(_board_NO, axis, ToPulses(velocity));
        }

        private static void SleepWithCancel(CancellationToken ct, int ms)
        {
            if (ct.WaitHandle.WaitOne(ms)) ct.ThrowIfCancellationRequested();
        }

        private static string AxisName(ushort axis)
        {
            return axis == 0 ? "X" : "Y";
        }

        /// <summary>追加一条回零诊断记录（动作前后原始现场与驱动返回值）。</summary>
        private void NoteDiag(string text)
        {
            _homeDiag = _homeDiag == null ? text : _homeDiag + " | " + text;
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
                short n;
                lock (_dllLock) n = Native9030.InitCard_9030(0, 0, 0, 0, 0, 0);   // 初始化时已经设置卡的工作模式
                if (n != 0)
                {
                    return "9030初始化失败！";
                }
                _initialized = true;


                setAxisLim(0);    // 设置X轴限位
                setAxisLim(1);    // 设置Y轴限位
                lock (_dllLock)
                {
                    Native9030.Home_9030(0, 0);   // 设置home点
                    Native9030.Home_9030(0, 1);

                    Native9030.SetAxisWorkMode_9030(0, 0, 1);   // 设工作模式
                    Native9030.SetAxisWorkMode_9030(0, 1, 1);
                }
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

                _guardPrevX = null;
                _guardPrevY = null;

                StartSoftLimitGuard();
                return null;
            }
        }

        /// <summary>退出：先 Stop() 再 ExitCard_9030(0)</summary>
        public void Exit()
        {
            if (!_initialized) return;
            Stop();
            StopSoftLimitGuard();
            lock (_dllLock) Native9030.ExitCard_9030(_board_NO);
            lock (_lock)
            {
                _scriptSteps.Clear();
                _resumeIndex = 0;
                _scriptPaused = false;
                _homing = false;
                _guardPrevX = null;
                _guardPrevY = null;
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
            lock (_dllLock)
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
            lock (_dllLock)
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
            MoveAxis(axis, position, CancellationToken.None);
        }

        private void RequireInitialized()
        {
            if (!_initialized) throw new InvalidOperationException("平台未初始化，请先初始化");
        }

        private void MoveAxis(ushort axis, float position, CancellationToken ct)
        {
            lock (_lock)
            {
                RequireInitialized();
                ct.ThrowIfCancellationRequested();
                if (_softLimitsEnabled && !_calibrating && !IsHomingActive())
                {
                    if (axis == 0) _targetX = position;
                    else _targetY = position;
                    _softLimitTripped = false;
                    _softLimitMessage = null;
                }
                short motorRet = 0, posRet = 0, startRunRet = 0;
                lock (_dllLock)
                {
                    motorRet = Native9030.SetAxisMotorOnOff_9030(_board_NO, axis, 0);
                    posRet = Native9030.SetAxisPos_9030(_board_NO, axis, ToPulses(position));
                    startRunRet = Native9030.StartAxis_9030(_board_NO, axis);
                }
                if (_homing)
                {
                    NoteDiag("下发 " + AxisName(axis) + " -> " + position.ToString("0.###") +
                        "mm motor=" + motorRet + " setPos=" + posRet + " start=" + startRunRet);
                }
            }
        }

        /// <summary>
        /// 回零专用的下发封装：先下发，失败时读卡错误号；若卡仍在停止/运动过渡态
        /// （Error 20/4），等待收敛后最多重试一次。命令已被卡接受（setPos=0 且 start=0）
        /// 时绝不重发，保证严格单发不变量。
        /// </summary>
        private void MoveAxisForHome(ushort axis, float position, CancellationToken ct)
        {
            short posRet = 0, startRunRet = 0;
            lock (_lock)
            {
                RequireInitialized();
                ct.ThrowIfCancellationRequested();
                lock (_dllLock)
                {
                    Native9030.SetAxisMotorOnOff_9030(_board_NO, axis, 0);
                    posRet = Native9030.SetAxisPos_9030(_board_NO, axis, ToPulses(position));
                    startRunRet = Native9030.StartAxis_9030(_board_NO, axis);
                }
                if (IsHomingActive())
                {
                    NoteDiag("回零下发 " + AxisName(axis) + " -> " + position.ToString("0.###") +
                        "mm setPos=" + posRet + " start=" + startRunRet);
                }
            }
            if (posRet == 0 && startRunRet == 0) return;   // 命令已被卡接受，绝不重发
            uint errNo = 0, funcNo = 0;
            TryReadCardError(1, out errNo, out funcNo);
            NoteDiag("回零下发被拒 setPos=" + posRet + " start=" + startRunRet +
                " errNo=" + errNo + " funcNo=" + funcNo);
            if (errNo == 20 || errNo == 4)
            {
                // 卡仍在停止/运动过渡态：等待收敛后重试一次
                WaitAbortSettle(axis, ct);
                SleepWithCancel(ct, 50);
                lock (_lock)
                {
                    RequireInitialized();
                    ct.ThrowIfCancellationRequested();
                    short rPos = 0, rStart = 0;
                    lock (_dllLock)
                    {
                        Native9030.SetAxisMotorOnOff_9030(_board_NO, axis, 0);
                        rPos = Native9030.SetAxisPos_9030(_board_NO, axis, ToPulses(position));
                        rStart = Native9030.StartAxis_9030(_board_NO, axis);
                    }
                    NoteDiag("回零重试下发 setPos=" + rPos + " start=" + rStart);
                }
            }
        }

        private void AbortAxis(ushort axis)
        {
            lock (_dllLock)
            {
                Native9030.AbortAxis_9030(_board_NO, axis);
                Interlocked.Exchange(ref _lastAbortTick, Stopwatch.GetTimestamp());
            }
        }

        private void AbortBoth()
        {
            lock (_dllLock)
            {
                Native9030.AbortAxis_9030(_board_NO, 0);
                Native9030.AbortAxis_9030(_board_NO, 1);
                Interlocked.Exchange(ref _lastAbortTick, Stopwatch.GetTimestamp());
            }
        }

        /// <summary>回零是否进行中（含脚本内 HOMEX/HOMEY 的嵌套回零）。</summary>
        private bool IsHomingActive()
        {
            return _homing || Thread.VolatileRead(ref _homingDepth) > 0
                || (_homeThread != null && _homeThread.IsAlive);
        }

        /// <summary>
        /// 等待 AbortAxis 的减速停止收敛：先等轴状态脱离「运动中」，再补足 50ms
        /// （远超 9030 文档中 AbortAxis_9030 的 10ms 减速窗，彻底避开 Error 20「轴在停止过程」）。
        /// </summary>
        private void WaitAbortSettle(ushort axis, CancellationToken ct)
        {
            var sw = Stopwatch.StartNew();
            while (ReadAxisState(axis) == 1)
            {
                if (sw.ElapsedMilliseconds >= 500) break;   // 上限 500ms
                ct.ThrowIfCancellationRequested();
                SleepWithCancel(ct, 10);
            }
            long lastAbort = Interlocked.Read(ref _lastAbortTick);
            if (lastAbort != 0)
            {
                long elapsedMs = (long)(Stopwatch.GetTimestamp() - lastAbort) * 1000 / Stopwatch.Frequency;
                if (elapsedMs < 0) elapsedMs = 0;   // 时间戳回绕保护
                long remaining = 50 - elapsedMs;
                if (remaining > 0) SleepWithCancel(ct, (int)remaining);
            }
        }

        /// <summary>读取控制卡最近一次错误号/功能号；旧版 DLL 无此导出时安全兜底。</summary>
        private bool TryReadCardError(short cleanFlag, out uint errNo, out uint funcNo)
        {
            errNo = 0;
            funcNo = 0;
            lock (_dllLock)
            {
                try
                {
                    short ret = Native9030.GetErrorNo_9030(_board_NO, cleanFlag, out errNo, out funcNo);
                    return ret == 1;
                }
                catch
                {
                    return false;   // 旧版 DLL 无此导出，避免崩溃
                }
            }
        }

        private void axisMoveSyn(ushort axis, float position, CancellationToken ct)
        {
            MoveAxis(axis, position, ct);
            float lastPos = ReadAxisPos(axis);
            var progress = Stopwatch.StartNew();
            string name = axis == 0 ? "X" : "Y";
            do
            {
                SleepWithCancel(ct, 20);
                short state = ReadAxisState(axis);
                if (state == 0) return;
                if (state != 1)
                {
                    AbortAxis(axis);
                    throw new InvalidOperationException(name + " 轴异常停止，状态码 " + state);
                }
                float pos = ReadAxisPos(axis);
                if (Math.Abs(position - pos) < 0.001f) return;
                if (Math.Abs(pos - lastPos) >= 0.005f)
                {
                    lastPos = pos;
                    progress.Restart();
                }
                else if (progress.ElapsedMilliseconds >= 5000)
                {
                    AbortAxis(axis);
                    throw new TimeoutException(name + " 轴运动停滞，5 秒内位移不足 0.005 mm");
                }
            } while (true);
        }

        // ================= 回零命令（后台顺序执行，避免两个裸线程抢 DLL） =================

        /// <summary>
        /// 回零位：x / y / both，在后台线程顺序执行 GoHomeX()/GoHomeY()，
        /// 可被 Stop() 取消；正在回零时返回错误。
        /// </summary>
        public string Home(string axis)
        {
            RequireInitialized();
            lock (_lock)
            {
                if (_homing || (_homeThread != null && _homeThread.IsAlive))
                {
                    return "回零正在执行，请稍候再试";
                }
                bool needAbort = (_scriptThread != null && _scriptThread.IsAlive)
                    || (_calThread != null && _calThread.IsAlive)
                    || ReadAxisState(0) == 1 || ReadAxisState(1) == 1;
                if (_scriptCts != null) _scriptCts.Cancel();
                if (_calCts != null) _calCts.Cancel();
                if (needAbort) AbortBoth();
                // 回零开始时清空看门狗位置基线，防止回零前后坐标跨零点导致误判漂移
                _guardPrevX = null;
                _guardPrevY = null;
                // 提前置位 _homing，消除 JoinWorkers 期间 StartSoftLimitGuard 抢入的锁间隙
                _homing = true;
            }
            if (!JoinWorkers(_scriptThread, _calThread))
            {
                lock (_lock) { _homing = false; }
                return "旧任务尚未停止，请稍后重试回零";
            }
            lock (_lock)
            {
                _homeCts = new CancellationTokenSource();
                _homeCompleted = false;
                _homeError = null;
                _homeDiag = null;
                _homing = true;
                // 回零抢占脚本后清空旧脚本暂停态与旧软限位标志，避免 UI 残余「已暂停」
                _scriptSteps.Clear();
                _resumeIndex = 0;
                _scriptPaused = false;
                _scriptError = null;
                _softLimitTripped = false;
                _softLimitMessage = null;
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
                        // 双轴回零全部成功完成（未被取消）才标记完成
                        if (axis == "both" && !ct.IsCancellationRequested)
                        {
                            lock (_lock) { _homeCompleted = true; }
                        }
                    }
                    catch (OperationCanceledException)
                    {
                        // 回零被 Stop() 取消：正常结束，不标记完成
                    }
                    catch (Exception ex)
                    {
                        // 回零失败（如找不到负限位）：不标记完成，记录错误供状态查询
                        lock (_lock) { _homeError = ex.Message; }
                    }
                    finally
                    {
                        _homing = false;
                        // 回零结束后清空看门狗位置基线，防止回零前后坐标跨零点导致误判漂移（加锁与 CheckSoftLimits 一致）
                        lock (_lock)
                        {
                            _guardPrevX = null;
                            _guardPrevY = null;
                        }
                    }
                });
                _homeThread.IsBackground = true;
                _homeThread.Start();
                return null;
            }
        }

        // ================= 实时软限位（40mm 默认 + 20ms 看门狗） =================

        /// <summary>启动 20ms 软限位看门狗后台线程。</summary>
        private void StartSoftLimitGuard()
        {
            if (_softLimitGuardThread != null && _softLimitGuardThread.IsAlive) return;
            _softLimitGuardThread = new Thread(() =>
            {
                while (_initialized)
                {
                    try { Thread.Sleep(20); } catch { break; }
                    if (!_initialized || !_softLimitsEnabled || _calibrating) continue;
                    if (IsHomingActive()) continue;
                    lock (_lock)
                    {
                        if (_initialized && !_calibrating && !IsHomingActive())
                            CheckSoftLimits();
                    }
                }
            });
            _softLimitGuardThread.IsBackground = true;
            _softLimitGuardThread.Start();
        }

        /// <summary>停止软限位看门狗线程。</summary>
        private void StopSoftLimitGuard()
        {
            _initialized = false;
            if (_softLimitGuardThread != null && _softLimitGuardThread.IsAlive)
            {
                _softLimitGuardThread.Join(200);
            }
            _softLimitGuardThread = null;
        }

        /// <summary>20ms 看门狗：运动中实时位置到达/超过软限位立刻急停。</summary>
        private void CheckSoftLimits()
        {
            if (IsHomingActive()) return;
            try
            {
                // X 轴
                if (_softXMax.HasValue && _softXMin.HasValue)
                {
                    short xState = ReadAxisState(0);
                    if (xState == 1)
                    {
                        float pos = ReadAxisPos(0);
                        bool overMax = (pos > _softXMax.Value + 0.05f && _targetX > _softXMax.Value + 0.001f)
                            || (pos > _softXMax.Value + 0.25f && (!_guardPrevX.HasValue || pos > _guardPrevX.Value + 0.005f));
                        _guardPrevX = pos;
                        if (overMax)
                        {
                            TriggerSoftLimit("X");
                            return;
                        }
                        if (pos < _softXMin.Value - 0.05f && _targetX < _softXMin.Value - 0.001f)
                        {
                            TriggerSoftLimit("X");
                            return;
                        }
                    }
                }
                // Y 轴
                if (_softYMax.HasValue && _softYMin.HasValue)
                {
                    short yState = ReadAxisState(1);
                    if (yState == 1)
                    {
                        float pos = ReadAxisPos(1);
                        bool overMax = (pos > _softYMax.Value + 0.05f && _targetY > _softYMax.Value + 0.001f)
                            || (pos > _softYMax.Value + 0.25f && (!_guardPrevY.HasValue || pos > _guardPrevY.Value + 0.005f));
                        _guardPrevY = pos;
                        if (overMax)
                        {
                            TriggerSoftLimit("Y");
                            return;
                        }
                        if (pos < _softYMin.Value - 0.05f && _targetY < _softYMin.Value - 0.001f)
                        {
                            TriggerSoftLimit("Y");
                            return;
                        }
                    }
                }
            }
            catch { /* 看门狗异常忽略 */ }
        }

        /// <summary>触发软限位急停。</summary>
        private void TriggerSoftLimit(string axisName)
        {
            _softLimitTripped = true;
            _softLimitMessage = "触发安全软限位：" + axisName + " 轴已到达 " + (axisName == "X" ? _softXMax.Value : _softYMax.Value).ToString("0.0") + " mm，已自动立即停止";
            CancelAndAbort();
        }

        /// <summary>设置软限位参数（部分轴可 null 表示该轴不启用）。</summary>
        public void SetSoftLimits(bool enabled, float? xMin, float? xMax, float? yMin, float? yMax)
        {
            lock (_lock)
            {
                _softLimitsEnabled = enabled;
                _softXMin = xMin;
                _softXMax = xMax;
                _softYMin = yMin;
                _softYMax = yMax;
                _softLimitTripped = false;
                _softLimitMessage = null;
                _guardPrevX = null;
                _guardPrevY = null;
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
        /// 安全寻零：最多 48mm（适配 45mm 导轨），只有真正触发物理负限位
        /// （X: IO1==1 或 state==-8；Y: IO4==1 或 state==-8）才建立 0 点，
        /// 否则继续追加 -60mm，避免断电重启后停在半路被误设为零点。
        /// 结束后恢复限位保护与用户最近一次设置的速度/加速度。
        /// </summary>
        private void HomeAxis(ushort axis, CancellationToken ct)
        {
            Interlocked.Increment(ref _homingDepth);
            float userSpeed = axis == 0 ? _lastXSpeed : _lastYSpeed;
            float userAcc = axis == 0 ? _lastXAcc : _lastYAcc;
            short ioIndex = axis == 0 ? (short)1 : (short)4;
            float hitPos;
            NoteDiag("回零开始 " + AxisName(axis) +
                " 动作前 pos=" + ReadAxisPos(axis).ToString("0.###") +
                " state=" + ReadAxisState(axis) + " io=" + ReadIOBit(ioIndex));
            try
            {
                // 等待可能存在的 AbortAxis 减速停止收敛后再下发，避免撞上 Error 20「轴在停止过程」
                WaitAbortSettle(axis, ct);
                SetAxisAcc(axis, 10);
                SetAxisDec(axis, 10);
                SetAxisVel(axis, 5);
                setAxisLim(axis);

                if (!SeekNegativeLimit(axis, HOME_SEEK_BUDGET_MM, ct, out hitPos))
                {
                    string name = axis == 0 ? "X" : "Y";
                    throw new InvalidOperationException(
                        "未检测到 " + name + " 轴负限位开关，请检查开关接线");
                }

                // 取消限位，往正方向走以脱离开关，再重新设零
                CancelAxisLim(axis);
                SleepWithCancel(ct, 300);
                ZeroAxis(axis);

                // 脱离负限位：至少走 +1mm 脱离微动开关边缘，若 IO 仍为 1 最多再追加 2 次（总计 3mm）
                int escapes = 0;
                short escIo = ReadIOBit(ioIndex);   // 每次退让后只读取一次原始 IO
                do
                {
                    float escStart = ReadAxisPos(axis);
                    float escTarget = escStart + 1f;
                    MoveAxisForHome(axis, escTarget, ct);
                    WaitAxisStop(axis, escStart, escTarget, ct);
                    escapes++;
                    escIo = ReadIOBit(ioIndex);   // 退让后只读一次
                } while (escIo == 1 && escapes < 3);
                if (escIo == 1)
                {
                    // 仍未脱离：抛错退出，finally 会恢复限位保护，不会遗留限位关闭
                    AbortAxis(axis);
                    throw new InvalidOperationException(
                        (axis == 0 ? "X" : "Y") + " 轴回零后负限位开关仍未脱离（IO=" + escIo +
                        "，state=" + ReadAxisState(axis) + "），已停止");
                }
                if (escIo != 0)
                {
                    // IO 读数异常（如 -1）：不得视为释放，记录停轴前原始值、停轴报错
                    short stPre = ReadAxisState(axis);
                    float posPre = ReadAxisPos(axis);
                    NoteDiag("退让后 IO 异常 io=" + escIo + " state=" + stPre + " pos=" + posPre.ToString("0.###"));
                    AbortAxis(axis);
                    throw new InvalidOperationException(
                        (axis == 0 ? "X" : "Y") + " 轴退让后 IO 读数异常（IO=" + escIo +
                        "，state=" + stPre + "，pos=" + posPre.ToString("0.###") +
                        "），已安全停机，未误判为释放");
                }
                // 最终设零前确认 IO 释放、状态正常、未取消；读数异常不得视为释放
                ct.ThrowIfCancellationRequested();
                short finalState = ReadAxisState(axis);
                if (finalState != 0)
                {
                    AbortAxis(axis);
                    throw new InvalidOperationException(
                        (axis == 0 ? "X" : "Y") + " 轴回零后状态异常（state=" + finalState +
                        "），已安全停机");
                }
                setAxisLim(axis);
                ZeroAxis(axis);   // 设当前位置为0
                NoteDiag("回零完成 " + AxisName(axis) + " pos=" + ReadAxisPos(axis).ToString("0.###"));
            }
            finally
            {
                Interlocked.Decrement(ref _homingDepth);
                // 回零结束后清空看门狗位置基线，防止回零前后坐标跨零点导致误判漂移（加锁与 CheckSoftLimits 一致）
                lock (_lock)
                {
                    _guardPrevX = null;
                    _guardPrevY = null;
                }
                // 无论成功、失败还是取消，都恢复限位保护，避免失败留下限位关闭
                try { setAxisLim(axis); } catch { /* 停机阶段忽略硬件异常 */ }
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

        /// <summary>
        /// 等待轴停稳：以下发前的起点/目标为依据。
        /// 有界启动观察（1500ms），未启动即 AbortAxis 后报错退出，绝不落入正常停止判定；
        /// 启动后有界停滞检测（state=1 且位置 2 秒无进展即安全停机报错）；
        /// 正常停稳仅认 state==0，异常状态（如 -4）即 AbortAxis 报错退出；
        /// 停稳后校验方向正确且到达目标（允许合理脉冲/位置误差），短动作在首次读数前结束也能正确判定。
        /// 只有实际位移、方向正确、到达目标且正常停稳才返回，调用方再复核 IO 释放后才可清零。
        /// </summary>
        private void WaitAxisStop(ushort axis, float startPos, float target, CancellationToken ct)
        {
            // 启动稍迟时不能先固定睡：运动尚未开始就会提前返回，调用方会误读现场。先有界确认启动。
            var startup = Stopwatch.StartNew();
            bool started = false;
            while (startup.ElapsedMilliseconds < 1500)
            {
                ct.ThrowIfCancellationRequested();
                short state = ReadAxisState(axis);
                if (state == 1) { started = true; break; }
                if (state == 0 && Math.Abs(ReadAxisPos(axis) - startPos) >= 0.01f) { started = true; break; }   // 仅 state==0 且位置已变化才视为已启动
                SleepWithCancel(ct, 20);
            }
            if (!started)
            {
                // 从未启动：不能当作已停稳，否则上层会在 IO=0 时误设零
                NoteDiag("退让未启动 起点=" + startPos.ToString("0.###") + " 目标=" + target.ToString("0.###"));
                AbortAxis(axis);   // 安全停机，防止迟启动指令在抛错后执行
                throw new InvalidOperationException(
                    AxisName(axis) + " 轴退让指令有界观察后仍无启动（起点 " + startPos.ToString("0.###") +
                    "mm，目标 " + target.ToString("0.###") + "mm），未误判为停稳");
            }
            // 启动后等停稳：有界停滞检测
            float lastPos = ReadAxisPos(axis);
            var motion = Stopwatch.StartNew();
            while (true)
            {
                ct.ThrowIfCancellationRequested();
                short state = ReadAxisState(axis);
                float pos = ReadAxisPos(axis);
                if (state != 1)
                {
                    // Stop() 刚取消 ct 并 AbortBoth 后 state 落回 -4：先判取消，避免误报异常停止
                    ct.ThrowIfCancellationRequested();
                    if (state == 0)
                    {
                        break;   // 正常停稳（state==0）
                    }
                    // 异常状态（如 -4/-7）：非正常停止
                    NoteDiag("退让异常停止 state=" + state + " pos=" + pos.ToString("0.###"));
                    AbortAxis(axis);
                    throw new InvalidOperationException(
                        AxisName(axis) + " 轴退让异常停止（state=" + state +
                        ", pos=" + pos.ToString("0.###") + "），已安全停机");
                }
                if (Math.Abs(pos - lastPos) >= 0.005f)
                {
                    lastPos = pos;
                    motion.Restart();
                }
                else if (motion.ElapsedMilliseconds >= 2000)
                {
                    AbortAxis(axis);
                    NoteDiag("退让停滞 停轴前 pos=" + pos.ToString("0.###"));
                    throw new TimeoutException(
                        AxisName(axis) + " 轴退让停滞（pos=" + pos.ToString("0.###") + "），已安全停机");
                }
                SleepWithCancel(ct, 50);
            }
            // 停稳后校验：必须有实际位移才算停稳，避免未动误判
            float moved = Math.Abs(ReadAxisPos(axis) - startPos);
            if (moved < 0.05f)
            {
                NoteDiag("退让无实际位移 moved=" + moved.ToString("0.###") + " 起点=" + startPos.ToString("0.###"));
                AbortAxis(axis);
                throw new InvalidOperationException(
                    AxisName(axis) + " 轴退让实际位移不足（moved=" + moved.ToString("0.###") +
                    "mm，起点 " + startPos.ToString("0.###") + "mm，目标 " + target.ToString("0.###") +
                    "mm），未误判为停稳");
            }
            // 停稳后校验：方向正确且到达目标才算正常到位
            float finalPos = ReadAxisPos(axis);
            float tolerance = Math.Max(0.2f, Math.Abs(target - startPos) * 0.05f);
            bool correctDir = target >= startPos
                ? finalPos >= startPos - 0.01f
                : finalPos <= startPos + 0.01f;
            if (!correctDir || Math.Abs(finalPos - target) > tolerance)
            {
                NoteDiag("退让未到位 pos=" + finalPos.ToString("0.###") + " 起点=" + startPos.ToString("0.###") + " 目标=" + target.ToString("0.###"));
                AbortAxis(axis);
                throw new InvalidOperationException(
                    AxisName(axis) + " 轴退让未到位（pos=" + finalPos.ToString("0.###") +
                    "mm，起点 " + startPos.ToString("0.###") + "mm，目标 " + target.ToString("0.###") +
                    "mm，tolerance=" + tolerance.ToString("0.###") + "mm），已安全停机");
            }
        }

        /// <summary>
        /// 向负方向安全探测物理负限位。按 maxBudgetMm 分小段推进（每段最多 20mm），
        /// 累计指令行程绝不超过 maxBudgetMm，杜绝盲推超限。
        /// 每段为一次指令：有界启动观察后仍未启动、运动停滞、本段异常停止或未到目标即停稳，
        /// 均记录停轴前现场、AbortAxis 安全停机并报错退出，绝不重复下发同一指令；
        /// 只有本段正常完成（state==0 且到达目标）才进入下一段。
        /// 命中条件：X: IO1==1 或 state==-8；Y: IO4==1 或 state==-8。
        /// 命中后立即 AbortAxis 停稳并返回 true；预算耗尽未命中则 AbortAxis 停机保护并返回 false。
        /// </summary>
        private bool SeekNegativeLimit(ushort axis, float maxBudgetMm, CancellationToken ct, out float hitPos)
        {
            short ioIndex = axis == 0 ? (short)1 : (short)4;
            // 进入探测前先检查是否已在负限位上，若是直接命中
            if (ReadIOBit(ioIndex) == 1 || ReadAxisState(axis) == -8)
            {
                AbortAxis(axis);
                hitPos = ReadAxisPos(axis);
                return true;
            }
            float remaining = maxBudgetMm;
            while (remaining > 0.01f)
            {
                ct.ThrowIfCancellationRequested();
                float step = Math.Min(20f, remaining);
                float startPos = ReadAxisPos(axis);
                float target = startPos - step;
                MoveAxisForHome(axis, target, ct);

                // 有界启动观察：同一指令最多观察 STARTUP_WINDOW_MS，期间绝不重复下发。
                // state==1 或位置开始变化才算启动；命中限位立即返回；
                // 超时未启动时先 AbortAxis 停机保护，再按动作前捕获的原始现场报错。
                const int STARTUP_WINDOW_MS = 1500;
                bool started = false;
                short errState = 0;    // 动作前原始 state（AbortAxis 之前捕获）
                short errIo = 0;       // 动作前原始 io
                float errPos = startPos;
                var startup = Stopwatch.StartNew();
                while (startup.ElapsedMilliseconds < STARTUP_WINDOW_MS)
                {
                    ct.ThrowIfCancellationRequested();
                    short state = ReadAxisState(axis);
                    short io = ReadIOBit(ioIndex);
                    float pos = ReadAxisPos(axis);
                    if (io == 1 || state == -8)
                    {
                        AbortAxis(axis);
                        hitPos = ReadAxisPos(axis);
                        NoteDiag("命中负限位 pos=" + hitPos.ToString("0.###") + " io=" + io + " state=" + state);
                        return true;
                    }
                    if (state == 1 || (state == 0 && Math.Abs(pos - startPos) >= 0.01f))
                    {
                        started = true;
                        NoteDiag("启动确认 用时 " + startup.ElapsedMilliseconds + "ms state=" + state +
                            " pos=" + pos.ToString("0.###"));
                        break;
                    }
                    errState = state; errIo = io; errPos = pos;
                    SleepWithCancel(ct, 20);
                }
                if (!started)
                {
                    // 同一指令有界观察后仍无启动：记录停轴前现场，安全停机报错退出，不重复下发
                    NoteDiag("启动超时(" + STARTUP_WINDOW_MS + "ms) 停轴前现场 state=" + errState +
                        " io=" + errIo + " pos=" + errPos.ToString("0.###"));
                    hitPos = errPos;
                    AbortAxis(axis);   // 安全停机
                    throw new InvalidOperationException(
                        AxisName(axis) + " 轴回零探测指令有界观察后仍无启动（state=" + errState +
                        ", io=" + errIo + ", pos=" + errPos.ToString("0.###") +
                        "），已安全停机，未盲目重发");
                }

                // 主运动轮询：有界停滞检测，state 异常或位置无进展即安全停机报错退出
                float lastPos = ReadAxisPos(axis);
                var motion = Stopwatch.StartNew();
                while (true)
                {
                    ct.ThrowIfCancellationRequested();
                    short state = ReadAxisState(axis);
                    short io = ReadIOBit(ioIndex);
                    float pos = ReadAxisPos(axis);
                    if (io == 1 || state == -8)
                    {
                        AbortAxis(axis);
                        hitPos = ReadAxisPos(axis);
                        NoteDiag("命中负限位 pos=" + hitPos.ToString("0.###") + " io=" + io + " state=" + state);
                        return true;
                    }
                    if (state != 1)
                    {
                        // Stop() 刚取消 ct 并 AbortBoth 后 state 落回 -4：先判取消，避免误报异常停止
                        ct.ThrowIfCancellationRequested();
                        if (state == 0)
                        {
                            // 正常停稳：校验是否到达本段目标
                            float segPos = ReadAxisPos(axis);
                            float segTol = Math.Max(0.2f, Math.Abs(target - startPos) * 0.05f);
                            if (Math.Abs(segPos - target) > segTol)
                            {
                                NoteDiag("本段未到目标即停稳 pos=" + segPos.ToString("0.###") + " 目标=" + target.ToString("0.#####"));
                                hitPos = segPos;
                                AbortAxis(axis);
                                throw new InvalidOperationException(
                                    AxisName(axis) + " 轴回零探测本段未到目标即停稳（pos=" + segPos.ToString("0.###") +
                                    "mm，目标 " + target.ToString("0.###") + "mm），已安全停机");
                            }
                            break;   // 本段正常完成
                        }
                        // 异常状态（如 -4/-7）：非正常停止。先复读一次 IO，微动开关边缘刚稳定闭合按命中处理
                        short recheckIo = ReadIOBit(ioIndex);
                        if (recheckIo == 1)
                        {
                            AbortAxis(axis);
                            hitPos = ReadAxisPos(axis);
                            NoteDiag("命中负限位 pos=" + hitPos.ToString("0.###") + " io=" + recheckIo + " state=" + state);
                            return true;
                        }
                        uint errNo = 0, funcNo = 0;
                        TryReadCardError(0, out errNo, out funcNo);
                        NoteDiag("本段异常停止 state=" + state + " pos=" + pos.ToString("0.###") + " io=" + io + " errNo=" + errNo + " funcNo=" + funcNo);
                        hitPos = pos;
                        AbortAxis(axis);
                        throw new InvalidOperationException(
                            AxisName(axis) + " 轴回零探测本段异常停止（state=" + state +
                            ", pos=" + pos.ToString("0.###") + (io != 0 ? ", io=" + io : "") +
                            (errNo != 0 ? ", errNo=" + errNo : "") + "），已安全停机");
                    }
                    if (Math.Abs(pos - lastPos) >= 0.005f)
                    {
                        lastPos = pos;
                        motion.Restart();
                    }
                    else if (motion.ElapsedMilliseconds >= 2000)
                    {
                        // 有界停滞：state 仍为 1 但位置 2 秒无进展，安全停机报错退出
                        NoteDiag("运动停滞 停轴前现场 state=" + state + " io=" + io + " pos=" + pos.ToString("0.###"));
                        hitPos = pos;
                        AbortAxis(axis);
                        throw new InvalidOperationException(
                            AxisName(axis) + " 轴回零探测运动停滞（state=" + state +
                            ", io=" + io + ", pos=" + pos.ToString("0.###") +
                            "），已安全停机，未盲目重发");
                    }
                    SleepWithCancel(ct, 20);
                }
                // 本段正常停稳：校验实际位移，无进展即安全停机报错退出，不重复下发
                float moved = Math.Abs(ReadAxisPos(axis) - startPos);
                if (moved < 0.05f)
                {
                    AbortAxis(axis);
                    throw new InvalidOperationException(
                        AxisName(axis) + " 轴回零探测本段无进展（moved=" + moved.ToString("0.###") +
                        "），已安全停机，未盲目重发");
                }
                remaining -= moved;   // 正常完成一段后才进入下一段，行程预算不放宽
            }
            AbortAxis(axis);
            hitPos = ReadAxisPos(axis);
            return false;
        }

        /// <summary>
        /// 向正方向安全探测物理正限位。按 maxBudgetMm 分小段推进（每段最多 20mm），
        /// 累计指令行程绝不超过 maxBudgetMm，杜绝盲推超限。
        /// 命中条件：X: IO3==1 或 state==-7（正限位停止）；Y: IO6==1 或 state==-7。
        /// 命中后立即 AbortAxis 停稳并返回 true；预算耗尽未命中则 AbortAxis 停机保护并返回 false。
        /// </summary>
        private bool SeekPositiveLimit(ushort axis, float maxBudgetMm, CancellationToken ct, out float hitPos)
        {
            short ioIndex = axis == 0 ? (short)3 : (short)6;
            float remaining = maxBudgetMm;
            while (remaining > 0.01f)
            {
                ct.ThrowIfCancellationRequested();
                float step = Math.Min(20f, remaining);
                float target = ReadAxisPos(axis) + step;
                MoveAxis(axis, target, ct);
                SleepWithCancel(ct, 40);
                while (true)
                {
                    ct.ThrowIfCancellationRequested();
                    short state = ReadAxisState(axis);
                    short io = ReadIOBit(ioIndex);
                    if (io == 1 || state == -7)
                    {
                        AbortAxis(axis);
                        hitPos = ReadAxisPos(axis);
                        return true;
                    }
                    if (state != 1)
                    {
                        break;   // 本段走完但正限位开关未触发
                    }
                    SleepWithCancel(ct, 20);
                }
                remaining -= step;
            }
            AbortAxis(axis);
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
            RequireInitialized();
            lock (_lock)
            {
                if (_scriptRunning)
                {
                    return "程序正在执行，请终止程序后再执行";
                }
                if (_calibrating || (_homeThread != null && _homeThread.IsAlive))
                    return "平台正在回零或标定，请稍后执行";
                SettleManualMotion();
                // 新脚本重置旧的暂停断点
                _scriptSteps.Clear();
                _resumeIndex = 0;
                _scriptPaused = false;
                ParseSteps(codes);
                ValidateRemainingSteps();
                _scriptError = null;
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

        private void SettleManualMotion()
        {
            if (ReadAxisState(0) != 1 && ReadAxisState(1) != 1) return;
            AbortBoth();
            var elapsed = Stopwatch.StartNew();
            while (ReadAxisState(0) == 1 || ReadAxisState(1) == 1)
            {
                if (elapsed.ElapsedMilliseconds >= 800)
                    throw new TimeoutException("双轴在 800 ms 内未停稳，已拦截程序执行");
                Thread.Sleep(10);
            }
        }

        private void ValidateRemainingSteps()
        {
            if (!_softLimitsEnabled) return;
            float[] pos = { ReadAxisPos(0), ReadAxisPos(1) };
            for (int i = _resumeIndex; i < _scriptSteps.Count; i++)
            {
                ScriptStep step = _scriptSteps[i];
                ushort axis = step.Axis;
                if (step.IsHome)
                {
                    pos[axis] = 0;
                    continue;
                }
                float target = step.IsRelative && !step.Resolved ? pos[axis] + step.Delta : step.Target;
                float? lo = axis == 0 ? _softXMin : _softYMin;
                float? hi = axis == 0 ? _softXMax : _softYMax;
                if (hi.HasValue && !(target >= lo.GetValueOrDefault() && target <= hi.Value))
                    throw new InvalidOperationException((axis == 0 ? "X" : "Y") + " 轴目标 " + target + " mm 超出标定行程");
                pos[axis] = target;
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
                if (_calibrating || (_homeThread != null && _homeThread.IsAlive))
                    return "平台正在回零或标定，请稍后执行";
                SettleManualMotion();
                ValidateRemainingSteps();
                _scriptError = null;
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
            catch (Exception ex)
            {
                _scriptError = ex.Message;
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
        /// 支持单轴标定：axes = "x" / "y" / "both"（默认 both）。
        /// maxSeekMm 为安全探测上限（默认 60mm，须在 [5, 200] 范围内）。
        /// 后台线程运行，可用 Stop() 立即取消并 AbortAxis 刹停。
        /// </summary>
        public string CalibrateLimits(string axes = "both", float maxSeekMm = 45f)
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
                // 参数校验
                string axesLower = (axes ?? "both").Trim().ToLowerInvariant();
                if (axesLower != "x" && axesLower != "y" && axesLower != "both")
                {
                    return "axes 参数必须为 x、y 或 both";
                }
                if (float.IsNaN(maxSeekMm) || float.IsInfinity(maxSeekMm) || maxSeekMm < 5.0f || maxSeekMm > 200.0f)
                {
                    return "max_seek_mm 须为有限数且在 [5.0, 200.0] 范围内";
                }
                _calibrationError = null;
                _calibrationStage = "正在开启硬件限位并切换低速...";
                _calibrating = true;
                _calCts = new CancellationTokenSource();
                CancellationToken ct = _calCts.Token;
                _calThread = new Thread(() => CalibrationWorker(axesLower, maxSeekMm, ct));
                _calThread.IsBackground = true;
                _calThread.Start();
                return null;
            }
        }

        private void CalibrationWorker(string axes, float maxSeekMm, CancellationToken ct)
        {
            float userXSpeed = _lastXSpeed, userYSpeed = _lastYSpeed;
            float userXAcc = _lastXAcc, userYAcc = _lastYAcc;
            bool calX = axes == "x" || axes == "both";
            bool calY = axes == "y" || axes == "both";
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

                float xMax = 0f;
                float yMax = 0f;

                // ---- X 轴：低速找负限位建立 0 点，再测正限位行程 ----
                if (calX)
                {
                    _calibrationStage = "正在低速寻找 X 轴负限位 (0 mm)...";
                    float hitX;
                    if (!SeekNegativeLimit(0, maxSeekMm, ct, out hitX))
                    {
                        _calibrationError = "在安全探测上限 " + maxSeekMm + " mm 内未检测到 X 轴负限位开关（IO1），已自动停机保护";
                        _calibrationStage = "标定中止";
                        return;
                    }
                    CancelAxisLim(0);
                    SleepWithCancel(ct, 500);
                    ZeroAxis(0);
                    float escStart = ReadAxisPos(0);
                    MoveAxis(0, escStart + 1f, ct);
                    WaitAxisStop(0, escStart, escStart + 1f, ct);
                    setAxisLim(0);
                    ZeroAxis(0);

                    _calibrationStage = "正在低速测量 X 轴正限位行程...";
                    float rawXMax;
                    if (!SeekPositiveLimit(0, maxSeekMm, ct, out rawXMax))
                    {
                        _calibrationError = "在安全探测上限 " + maxSeekMm + " mm 内未检测到 X 轴正限位开关（IO3），已自动停机保护";
                        _calibrationStage = "标定中止";
                        return;
                    }
                    CancelAxisLim(0);
                    float backStart = ReadAxisPos(0);
                    float backTarget = Math.Max(0f, rawXMax - 1f);
                    MoveAxis(0, backTarget, ct);
                    WaitAxisStop(0, backStart, backTarget, ct);
                    setAxisLim(0);
                    xMax = Math.Max(0f, (float)Math.Round(rawXMax - 1.0f, 1));
                }

                // ---- Y 轴：完全对称 ----
                if (calY)
                {
                    _calibrationStage = "正在低速寻找 Y 轴负限位 (0 mm)...";
                    float hitY;
                    if (!SeekNegativeLimit(1, maxSeekMm, ct, out hitY))
                    {
                        _calibrationError = "在安全探测上限 " + maxSeekMm + " mm 内未检测到 Y 轴负限位开关（IO4），已自动停机保护";
                        _calibrationStage = "标定中止";
                        return;
                    }
                    CancelAxisLim(1);
                    SleepWithCancel(ct, 500);
                    ZeroAxis(1);
                    float escStartY = ReadAxisPos(1);
                    MoveAxis(1, escStartY + 1f, ct);
                    WaitAxisStop(1, escStartY, escStartY + 1f, ct);
                    setAxisLim(1);
                    ZeroAxis(1);

                    _calibrationStage = "正在低速测量 Y 轴正限位行程...";
                    float rawYMax;
                    if (!SeekPositiveLimit(1, maxSeekMm, ct, out rawYMax))
                    {
                        _calibrationError = "在安全探测上限 " + maxSeekMm + " mm 内未检测到 Y 轴正限位开关（IO6），已自动停机保护";
                        _calibrationStage = "标定中止";
                        return;
                    }
                    CancelAxisLim(1);
                    float backStartY = ReadAxisPos(1);
                    float backTargetY = Math.Max(0f, rawYMax - 1f);
                    MoveAxis(1, backTargetY, ct);
                    WaitAxisStop(1, backStartY, backTargetY, ct);
                    setAxisLim(1);
                    yMax = Math.Max(0f, (float)Math.Round(rawYMax - 1.0f, 1));
                }

                // 仅回填本次标定轴的上限，未标定轴的 max 置 null
                _calibratedLimits = new Dictionary<string, object>
                {
                    { "x_min", 0f },
                    { "x_max", calX ? xMax : (object)null },
                    { "y_min", 0f },
                    { "y_max", calY ? yMax : (object)null },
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
            if (!_initialized) return;
            lock (_lock) CancelAndAbort();
            if (!JoinWorkers(_scriptThread, _calThread, _homeThread))
                throw new TimeoutException("旧任务未在 1 秒内退出，双轴已急停");
        }

        private void CancelAndAbort()
        {
            if (_scriptCts != null) _scriptCts.Cancel();
            if (_calCts != null) _calCts.Cancel();
            if (_homeCts != null) _homeCts.Cancel();
            AbortBoth();
        }

        private static bool JoinWorkers(params Thread[] workers)
        {
            var elapsed = Stopwatch.StartNew();
            foreach (Thread worker in workers)
            {
                if (worker != null && worker.IsAlive &&
                    !worker.Join(Math.Max(0, 1000 - (int)elapsed.ElapsedMilliseconds))) return false;
            }
            return true;
        }

        /// <summary>读取状态快照（位置/状态/IO1~6/IO1~16/脚本运行/限位）</summary>
        public Dictionary<string, object> ReadStatus()
        {
            if (!_initialized)
                return new Dictionary<string, object> { { "initialized", false } };
            var ioBits16 = new List<object>(16);
            lock (_dllLock)
            {
                for (short i = 1; i <= 16; i++) ioBits16.Add(ReadIOBit(i));
            }
            bool scriptRunning, scriptPaused;
            int scriptStep, scriptTotal;
            bool calibrating;
            // 回零进行中标志（后台线程存活）：Python 侧据此判断双轴回零是否真正完成
            bool homing = IsHomingActive();
            string homeError;
            bool homeCompleted;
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
                homeCompleted = _homeCompleted;
                homeError = _homeError;
            }
            return new Dictionary<string, object>
            {
                { "initialized", _initialized },
                { "x_pos", ReadAxisPos(0) },
                { "y_pos", ReadAxisPos(1) },
                { "x_state", ReadAxisState(0) },
                { "y_state", ReadAxisState(1) },
                { "io_bits", ioBits16.GetRange(0, 6) },
                { "io_bits_16", ioBits16 },
                { "script_running", scriptRunning },
                { "script_error", _scriptError },
                { "script_paused", scriptPaused },
                { "script_step", scriptStep },
                { "script_total", scriptTotal },
                { "homing", homing },
                { "home_completed", homeCompleted },
                { "home_error", homeError },
                { "home_diag", _homeDiag },
                { "calibrating", calibrating },
                { "calibration_stage", calibrationStage },
                { "calibration_error", calibrationError },
                { "calibrated_limits", calibratedLimits },
                { "limits_enabled", _limitsEnabled },
                { "soft_limited", _softLimitsEnabled },
                { "soft_limit_tripped", _softLimitTripped },
                { "soft_limit_message", _softLimitMessage },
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
            RequireInitialized();
            lock (_dllLock) Native9030.Home_9030(_board_NO, axis);
        }
    }
}
