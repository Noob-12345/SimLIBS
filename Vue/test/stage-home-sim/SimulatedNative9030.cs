// 9030 控制卡模拟驱动（仅用于 Vue/test/stage-home-sim 定向回归，不进构建产物）。
// 与真实 Native9030.cs 同签名同命名空间，替换 P/Invoke 为可编程的仿真状态机：
//   - StartupDelayMs：StartAxis 后延迟多久 state 才变为 1（模拟启动稍迟）
//   - StallState  ：非 0 时 StartAxis 后 state 恒为此值且位置不动（模拟卡无响应）
//   - StickyNegOnce触发负限位后 io 永不复位（模拟开关粘滞）
// 位移按真实时间推进（10000 脉冲/mm，速度由 SetAxisVel 决定），供回零时序回归使用。
using System;
using System.Diagnostics;
using System.Threading;

namespace SimLIBS.StageBridge
{
    internal static class Native9030
    {
        private const double PulsesPerMm = 10000.0;
        private const double NegLimitPulses = 0.0;      // 负限位位置（脉冲）
        private const double PosLimitPulses = 1000000.0; // 正限位位置（100mm）

        private static readonly object Sync = new object();
        private static double[] _pos = { 300000, 300000 };      // 脉冲
        private static double[] _target = { 300000, 300000 };
        private static double[] _vel = { 50000, 50000 };       // 脉冲/秒
        private static short[] _state = { 0, 0 };              // 0 待机 / 1 运动 / -8 负限位 / -7 正限位
        private static double[] _zeroOffset = { 0, 0 };
        private static bool[] _pending = { false, false };     // 已 StartAxis 未启动
        private static long[] _pendingSince = { 0, 0 };
        private static long[] _lastTick = { 0, 0 };
        private static bool[] _negTriggered = { false, false };
        private static bool[] _limConfig = { true, true };     // 限位停止配置是否启用（Mode=3）
        private static short[] _io = new short[33];            // 索引 1..32
        private static double[] _moveStartPos = { 0, 0 };     // 本次 StartAxis 调用时的位置
        private static bool[] _abnormalStopTriggered = { false, false };

        // ---- 场景参数（测试前置） ----
        public static int StartupDelayMs = 0;
        public static short StallState = 0;
        public static bool StickyNeg = false;
        public static bool FreezeMotion = false;        // 启动后位置冻结（state 仍为 1）
        public static bool FreezeAfterNegHit = false;  // 负限位命中后位置冻结
        public static bool BlockStartAfterNegHit = false; // 负限位命中后 StartAxis 不再启动
        public static int StartAxisCallCount = 0;       // StartAxis 调用计数（验证不重复下发）
        // ---- 回零竞态/诊断仿真开关（默认全关，不影响原有场景）----
        // AbortSettleMs>0：AbortAxis_9030 将轴置入该时长的停止过渡期并锁存 state=-4；
        // 过渡期内 SetAxisPos_9030 / StartAxis_9030 返回 -1 且 GetErrorNo_9030 报 ErrorNo=20。
        public static int AbortSettleMs = 0;
        // AbortAxis_9030 调用次数（验证静止空闲回零不无端触发 AbortAxis）。
        public static int AbortAxisCallCount = 0;
        // 命中负限位后前 N 次 ReadIOBit 返回 0，模拟微动开关边缘抖动。
        public static int LimitBounceZeroReads = 0;
        // ---- 内部停止过渡期状态 ----
        private static bool[] _aborting = { false, false };
        private static long[] _abortSince = { 0, 0 };
        private static int[] _negBounceRemaining = { 0, 0 };
        public static bool AbnormalIoAfterNegHit = false; // 负限位命中后 IO 返回异常值（如 -1）
        public static short AbnormalStopState = 0;       // 0=禁用；非0时移动达到阈值后置为此状态
        public static double AbnormalStopAfterMm = 0;    // 0=禁用；本次移动达到此位移后触发异常停止

        private static long NowMs()
        {
            return Stopwatch.GetTimestamp() * 1000 / Stopwatch.Frequency;
        }

        public static void ResetScenario()
        {
            lock (Sync)
            {
                StartupDelayMs = 0;
                StallState = 0;
                StickyNeg = false;
                FreezeMotion = false;
                FreezeAfterNegHit = false;
                BlockStartAfterNegHit = false;
                StartAxisCallCount = 0;
                AbortSettleMs = 0;
                AbortAxisCallCount = 0;
                LimitBounceZeroReads = 0;
                _aborting[0] = false; _aborting[1] = false;
                _abortSince[0] = 0; _abortSince[1] = 0;
                _negBounceRemaining[0] = 0; _negBounceRemaining[1] = 0;
                AbnormalIoAfterNegHit = false;
                AbnormalStopState = 0;
                AbnormalStopAfterMm = 0;
                _moveStartPos = new double[] { 0, 0 };
                _abnormalStopTriggered = new bool[] { false, false };
                _pos = new double[] { 300000, 300000 };
                _target = new double[] { 300000, 300000 };
                _vel = new double[] { 50000, 50000 };
                _state = new short[] { 0, 0 };
                _zeroOffset = new double[] { 0, 0 };
                _pending = new bool[] { false, false };
                _pendingSince = new long[] { 0, 0 };
                _lastTick = new long[] { 0, 0 };
                _negTriggered = new bool[] { false, false };
                _limConfig = new bool[] { true, true };
                Array.Clear(_io, 0, _io.Length);
            }
        }

        public static void SetAxisPosMm(int axis, double mm)
        {
            lock (Sync) { _pos[axis] = mm * PulsesPerMm; _target[axis] = _pos[axis]; _state[axis] = 0; }
        }

        public static bool LimitConfigEnabled(int axis)
        {
            lock (Sync) { return _limConfig[axis]; }
        }

        private static void Tick(int axis)
        {
            long now = NowMs();
            if (_aborting[axis])
            {
                if (now - _abortSince[axis] >= AbortSettleMs) { _aborting[axis] = false; _state[axis] = 0; }
                return;   // 停止过渡期内不推进运动
            }
            if (_pending[axis] && now - _pendingSince[axis] >= StartupDelayMs)
            {
                _pending[axis] = false;
                if (StallState != 0) { _state[axis] = StallState; return; }
                _state[axis] = 1;
                _lastTick[axis] = now;
            }
            if (_state[axis] != 1) return;
            // 有效位移后异常停止：移动达到阈值后置为异常状态并冻结
            if (AbnormalStopState != 0 && !_abnormalStopTriggered[axis] &&
                Math.Abs(_pos[axis] - _moveStartPos[axis]) >= AbnormalStopAfterMm * PulsesPerMm)
            {
                _abnormalStopTriggered[axis] = true;
                _state[axis] = AbnormalStopState;
                return;
            }
            if (FreezeMotion || (FreezeAfterNegHit && _negTriggered[axis])) return;   // 冻结位置但保持 state=1
            double dt = (now - _lastTick[axis]) / 1000.0;
            if (dt <= 0) return;
            _lastTick[axis] = now;
            double dir = Math.Sign(_target[axis] - _pos[axis]);
            if (dir == 0) { _state[axis] = 0; return; }
            double next = _pos[axis] + dir * _vel[axis] * dt;
            if ((dir < 0 && next <= NegLimitPulses) || (dir > 0 && next >= PosLimitPulses))
            {
                _pos[axis] = dir < 0 ? NegLimitPulses : PosLimitPulses;
                _state[axis] = dir < 0 ? (short)(-8) : (short)(-7);
                _negTriggered[axis] = true;
                _negBounceRemaining[axis] = LimitBounceZeroReads;
                return;
            }
            if ((dir < 0 && next <= _target[axis]) || (dir > 0 && next >= _target[axis]))
            {
                _pos[axis] = _target[axis];
                _state[axis] = 0;
                return;
            }
            _pos[axis] = next;
        }

        private static short StateOf(int axis)
        {
            Tick(axis);
            return _state[axis];
        }

        // ---- 与真实 Native9030.cs 同签名 ----

        public static short InitCard_9030(ushort Board_NO, short Axis0Mode, short Axis1Mode, short Axis2Mode, short Axis3Mode, short PWM_DA_Mode)
        {
            lock (Sync) { Array.Clear(_io, 0, _io.Length); _state = new short[] { 0, 0 }; }
            return 0;
        }

        public static short ExitCard_9030(ushort Board_NO)
        {
            lock (Sync) { _state = new short[] { 0, 0 }; _pending = new bool[] { false, false }; }
            return 0;
        }

        public static short SetAxisWorkMode_9030(ushort Board_NO, ushort Axis_No, ushort WorkMode) { return 0; }

        public static short SetAxisIO_9030(ushort Board_NO, ushort Axis_No, short PHN_flag, short Mode, short H_L_Act, short IO_index)
        {
            lock (Sync)
            {
                if (Axis_No <= 1)
                {
                    _limConfig[Axis_No] = (Mode == 3);
                }
            }
            return 0;
        }

        public static short SetAxisMotorOnOff_9030(ushort Board_NO, ushort Axis_No, short OnOff) { return 0; }

        public static short Home_9030(ushort Board_NO, ushort Axis_No)
        {
            lock (Sync) { _zeroOffset[Axis_No] = _pos[Axis_No]; }
            return 0;
        }

        public static short SetAxisAcc_9030(ushort Board_NO, ushort Axis_No, Int32 acceleration)
        {
            lock (Sync) { _vel[Axis_No] = Math.Max(_vel[Axis_No], acceleration); }
            return 0;
        }

        public static short SetAxisDec_9030(ushort Board_NO, ushort Axis_No, Int32 acceleration) { return 0; }
        public static short SetAxisStopDec_9030(ushort Board_NO, ushort Axis_No, Int32 acceleration) { return 0; }

        public static short SetAxisVel_9030(ushort Board_NO, ushort Axis_No, Int32 velocity)
        {
            lock (Sync) { _vel[Axis_No] = velocity; }
            return 0;
        }

        public static short SetAxisPos_9030(ushort Board_NO, ushort Axis_No, Int32 position)
        {
            lock (Sync)
            {
                if (InAbortSettle(Axis_No)) return -1;   // 停止过渡期内拒绝下发
                _target[Axis_No] = position;
            }
            return 0;
        }

        public static short StartAxis_9030(ushort Board_NO, ushort Axis_No)
        {
            lock (Sync)
            {
                StartAxisCallCount++;
                if (InAbortSettle(Axis_No)) return -1;   // 停止过渡期内拒绝启动并置 ErrorNo=20
                if (BlockStartAfterNegHit && _negTriggered[Axis_No])
                {
                    return 0;   // 负限位命中后的指令不再启动（模拟退让无响应）
                }
                _pending[Axis_No] = true;
                _pendingSince[Axis_No] = NowMs();
                _state[Axis_No] = 0;
                _moveStartPos[Axis_No] = _pos[Axis_No];
            }
            return 0;
        }

        public static short StopAxis_9030(ushort Board_NO, ushort Axis_No)
        {
            lock (Sync) { _state[Axis_No] = 0; _pending[Axis_No] = false; }
            return 0;
        }

        public static short AbortAxis_9030(ushort Board_NO, ushort Axis_No)
        {
            lock (Sync)
            {
                AbortAxisCallCount++;
                _pending[Axis_No] = false;
                if (AbortSettleMs > 0)
                {
                    _aborting[Axis_No] = true;
                    _abortSince[Axis_No] = NowMs();
                    _state[Axis_No] = -4;
                }
                else
                {
                    _state[Axis_No] = 0;
                }
            }
            return 0;
        }

        public static short ReadAxisState_9030(ushort Board_NO, ushort Axis_No)
        {
            lock (Sync) { return StateOf((int)Axis_No); }
        }

        public static long ReadAxisPos_9030(ushort Board_NO, ushort AxisN0)
        {
            lock (Sync)
            {
                Tick((int)AxisN0);
                return (long)(_pos[AxisN0] - _zeroOffset[AxisN0]);
            }
        }

        public static short ReadIOBit_9030(ushort Board_NO, short index)
        {
            lock (Sync)
            {
                for (int a = 0; a < 2; a++) Tick(a);
                if (index == 1 || index == 4)
                {
                    int axis = index == 1 ? 0 : 1;
                    if (_negTriggered[axis] && StickyNeg) return 1;
                    if (_negTriggered[axis] && AbnormalIoAfterNegHit) return -1;
                    if (_negTriggered[axis] && _negBounceRemaining[axis] > 0)
                    {
                        _negBounceRemaining[axis]--;
                        return 0;   // 微动开关边缘抖动：前 N 次读为 0
                    }
                    return _pos[axis] <= NegLimitPulses ? (short)1 : (short)0;
                }
                return _io[index];
            }
        }

        public static short GetErrorNo_9030(ushort Board_NO, short CleanFlag, out uint ErrorNo, out uint FuncNo)
        {
            ErrorNo = 0;
            FuncNo = 0;
            lock (Sync)
            {
                Tick(0); Tick(1);
                if (InAbortSettle(0) || InAbortSettle(1)) ErrorNo = 20;   // 轴在停止过程
            }
            return (short)(ErrorNo != 0 ? 1 : 0);   // 0=无错误，1=有错误（与 dfjzh9030dll.h 一致）
        }

        private static bool InAbortSettle(int axis)
        {
            return _aborting[axis] && NowMs() - _abortSince[axis] < AbortSettleMs;
        }

        public static short GoHome_9030(ushort Board_NO, ushort Axis_No, Int32 goHomeVel, Int32 LeaveHomeVel, Int32 LeaveHomePos, Int32 LookZIndexVel, Int32 PulseNum, short Z_IndexFlag)
        {
            lock (Sync) { _zeroOffset[Axis_No] = _pos[Axis_No]; }
            return 0;
        }

        public static short LookZIndex_9030(ushort Board_NO, ushort Axis_No, Int32 LookZIndexVel, Int32 PulseNum) { return 0; }
    }
}
