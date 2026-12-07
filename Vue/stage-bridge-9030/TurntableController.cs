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

        // ---- 脚本执行状态 ----
        private Thread _scriptThread;
        private CancellationTokenSource _scriptCts;
        private volatile bool _scriptRunning;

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

                return null;
            }
        }

        /// <summary>退出：先 Stop() 再 ExitCard_9030(0)</summary>
        public void Exit()
        {
            Stop();
            Native9030.ExitCard_9030(_board_NO);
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
            float xacc = 10;
            float xspeed = 5;
            SetAxisAcc(0, xacc);
            SetAxisDec(0, xacc);
            SetAxisVel(0, xspeed);
            setAxisLim(0);
            try
            {
                MoveAxis(0, -60);
                SleepWithCancel(ct, 500);
                short xstate = 0;
                short io = 3;
                while (true)
                {
                    ct.ThrowIfCancellationRequested();
                    xstate = ReadAxisState(0);   // 等于-8表示轴被负限位停止
                    io = ReadIOBit(1);           // 读取1口，数值为1表示负极限有信号
                    if (xstate != 1 || io == 1)
                    {
                        break;
                    }
                    SleepWithCancel(ct, 50);
                }
                // 取消限位，往正方向走2毫米
                CancelAxisLim(0);
                SleepWithCancel(ct, 500);
                Native9030.Home_9030(0, 0);
                MoveAxis(0, 1);
                SleepWithCancel(ct, 500);
                while (true)
                {
                    ct.ThrowIfCancellationRequested();
                    xstate = ReadAxisState(0);   // 等于1表示轴在运动中
                    if (xstate != 1)
                    {
                        break;
                    }
                    SleepWithCancel(ct, 50);
                }
                setAxisLim(0);
                Native9030.Home_9030(0, 0);   // 设当前位置为0
            }
            finally
            {
                // 停止时恢复限位，避免遗留已取消的限位状态
                if (ct.IsCancellationRequested)
                {
                    setAxisLim(0);
                }
            }
        }

        /// <summary>Y轴回零点，回到负极限点；停止时 finally 保证恢复限位</summary>
        public void GoHomeY(CancellationToken ct)
        {
            float xacc = 10;
            float xspeed = 5;
            SetAxisAcc(1, xacc);
            SetAxisDec(1, xacc);
            SetAxisVel(1, xspeed);
            setAxisLim(1);
            try
            {
                MoveAxis(1, -60);
                SleepWithCancel(ct, 500);
                short xstate = 0;
                short io = 3;
                while (true)
                {
                    ct.ThrowIfCancellationRequested();
                    xstate = ReadAxisState(1);   // 等于-8表示Y轴被负限位停止
                    io = ReadIOBit(4);           // 读取4口，数值为1表示Y轴负极限有信号
                    if (xstate != 1 || io == 1)
                    {
                        break;
                    }
                    SleepWithCancel(ct, 50);
                }
                // 取消限位，往正方向走2毫米
                CancelAxisLim(1);
                SleepWithCancel(ct, 500);
                Native9030.Home_9030(0, 1);
                MoveAxis(1, 1);
                SleepWithCancel(ct, 500);
                while (true)
                {
                    ct.ThrowIfCancellationRequested();
                    xstate = ReadAxisState(1);   // 等于1表示轴在运动中
                    if (xstate != 1)
                    {
                        break;
                    }
                    SleepWithCancel(ct, 50);
                }
                setAxisLim(1);
                Native9030.Home_9030(0, 1);   // 设当前位置为0
            }
            finally
            {
                // 停止时恢复限位，避免遗留已取消的限位状态
                if (ct.IsCancellationRequested)
                {
                    setAxisLim(1);
                }
            }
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
                _scriptCts = new CancellationTokenSource();
                _scriptThread = new Thread(() => codeWorker(codes, _scriptCts.Token));
                _scriptThread.IsBackground = true;
                _scriptRunning = true;
                _scriptThread.Start();
                return null;
            }
        }

        private void codeWorker(string[] strs, CancellationToken ct)
        {
            try
            {
                int num = strs.Length;
                for (int j = 0; j < num; j++)
                {
                    ct.ThrowIfCancellationRequested();
                    string one = strs[j];
                    char[] sp = { ',' };
                    string[] codeStr = one.Split(sp);
                    string fName = codeStr[0].Trim().ToUpper();   // 指令名转大写
                    switch (fName)
                    {
                        case "G":
                            FunG(codeStr, ct);
                            break;
                        case "HOMEX":
                            GoHomeX(ct);
                            break;
                        case "HOMEY":
                            GoHomeY(ct);
                            break;
                        case "X":
                            FunX(codeStr, ct);
                            break;
                        case "XI":
                            FunXI(codeStr, ct);
                            break;
                        case "Y":
                            FunY(codeStr, ct);
                            break;
                        case "YI":
                            FunYI(codeStr, ct);
                            break;
                    }
                }
            }
            catch (OperationCanceledException)
            {
                // 脚本被 Stop() 取消：正常结束
            }
            finally
            {
                _scriptRunning = false;
            }
        }

        /// <summary>弓形轨迹指令 G：走完X，走Y，走-X，增量走Y，走X，重复 count 次</summary>
        private void FunG(string[] ps, CancellationToken ct)
        {
            float xTarget = 0;
            float.TryParse(ps[1], out xTarget);
            float yStep = 0;
            float.TryParse(ps[2], out yStep);
            int count = 0;
            int.TryParse(ps[3], out count);

            float xstart = ReadAxisPos(0);
            float ystart = ReadAxisPos(1);
            float curY = ystart;
            for (int j = 0; j < count; j++)
            {
                axisMoveSyn(0, xstart + xTarget, ct);
                axisMoveSyn(1, curY + yStep, ct);
                curY = curY + yStep;
                axisMoveSyn(0, xstart, ct);
                axisMoveSyn(1, curY + yStep, ct);
                curY = curY + yStep;
            }
        }

        /// <summary>X轴移动到绝对坐标（同步）</summary>
        private void FunX(string[] ps, CancellationToken ct)
        {
            float target = 0;
            float.TryParse(ps[1], out target);
            axisMoveSyn(0, target, ct);
        }

        /// <summary>X轴相对当前位置增量移动（同步）</summary>
        private void FunXI(string[] ps, CancellationToken ct)
        {
            float target = 0;
            float.TryParse(ps[1], out target);
            float start = ReadAxisPos(0);
            axisMoveSyn(0, start + target, ct);
        }

        /// <summary>Y轴移动到绝对坐标（同步）</summary>
        private void FunY(string[] ps, CancellationToken ct)
        {
            float target = 0;
            float.TryParse(ps[1], out target);
            axisMoveSyn(1, target, ct);
        }

        /// <summary>
        /// Y轴相对当前位置增量移动（同步）。
        /// 注意：读取 ReadAxisPos(1)（Y 轴），修正原代码读 X 轴的笔误，避免 Y 轴增量指令撞机。
        /// </summary>
        private void FunYI(string[] ps, CancellationToken ct)
        {
            float target = 0;
            float.TryParse(ps[1], out target);
            float start = ReadAxisPos(1);
            axisMoveSyn(1, start + target, ct);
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
            return new Dictionary<string, object>
            {
                { "initialized", _initialized },
                { "x_pos", ReadAxisPos(0) },
                { "y_pos", ReadAxisPos(1) },
                { "x_state", ReadAxisState(0) },
                { "y_state", ReadAxisState(1) },
                { "io_bits", ioBits },
                { "script_running", _scriptRunning },
                { "limits_enabled", _limitsEnabled },
            };
        }

        /// <summary>设置参数（btnSetparam_Click）：下发 X/Y 的 Acc/Dec/Vel</summary>
        public void SetParams(float xSpeed, float ySpeed, float xAcc, float yAcc)
        {
            lock (_lock)
            {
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
