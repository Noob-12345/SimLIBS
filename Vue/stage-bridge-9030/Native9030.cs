// 9030 控制卡 x86 32-bit 原生互操作声明（1:1 迁移自 turntable_control.cs）。
// 仅声明 P/Invoke，不包含业务逻辑；DLL 搜索目录由 Program.cs 通过
// --dll-dir <path> 调用 ConfigureDllDirectory 在首次 P/Invoke 之前设置。
using System;
using System.Runtime.InteropServices;

namespace SimLIBS.StageBridge
{
    internal static class Native9030
    {
        // ---- dfjzh9030dll.dll P/Invoke 声明（与 turntable_control.cs 完全一致）----
        [DllImport("dfjzh9030dll.dll")]
        public static extern short InitCard_9030(ushort Board_NO, short Axis0Mode, short Axis1Mode, short Axis2Mode, short Axis3Mode, short PWM_DA_Mode);   // 初始化9030卡

        [DllImport("dfjzh9030dll.dll")]
        public static extern short ExitCard_9030(ushort Board_NO);     // 退出9030卡,并释放所占资源

        [DllImport("dfjzh9030dll.dll")]
        public static extern short SetAxisWorkMode_9030(ushort Board_NO, ushort Axis_No, ushort WorkMode);        // 设置轴工作模式

        [DllImport("dfjzh9030dll.dll")]
        public static extern short SetAxisOutMode_9030(ushort Board_NO, ushort Axis_No, short Mode_A, short Mode_B, short Mode_C);      // 设置轴的输出模式

        [DllImport("dfjzh9030dll.dll")]
        public static extern short SetAxisIO_9030(ushort Board_NO, ushort Axis_No, short PHN_flag, short Mode, short H_L_Act, short IO_index);       // 设置轴IO是否有效

        [DllImport("dfjzh9030dll.dll")]
        public static extern short SetAxisMotorOnOff_9030(ushort Board_NO, ushort Axis_No, short OnOff);      // 设轴电机On或Off，使能

        [DllImport("dfjzh9030dll.dll")]
        public static extern short HomeFB_9030(ushort Board_NO, ushort Axis_No);     // 轴位置编码器清零

        [DllImport("dfjzh9030dll.dll")]
        public static extern short Home_9030(ushort Board_NO, ushort Axis_No);       // 轴位置清零

        [DllImport("dfjzh9030dll.dll")]
        public static extern short SetAxisAcc_9030(ushort Board_NO, ushort Axis_No, Int32 acceleration);       // 设置轴的加速度

        [DllImport("dfjzh9030dll.dll")]
        public static extern short SetAxisDec_9030(ushort Board_NO, ushort Axis_No, Int32 acceleration);       // 设置轴的减速度

        [DllImport("dfjzh9030dll.dll")]
        public static extern short SetAxisStopDec_9030(ushort Board_NO, ushort Axis_No, Int32 acceleration);       // 设置轴的停止加速度

        [DllImport("dfjzh9030dll.dll")]
        public static extern short SetAxisVel_9030(ushort Board_NO, ushort Axis_No, Int32 velocity);           // 设置轴的速度

        [DllImport("dfjzh9030dll.dll")]
        public static extern short SetAxisPos_9030(ushort Board_NO, ushort Axis_No, Int32 position);           // 设置轴的位置

        [DllImport("dfjzh9030dll.dll")]
        public static extern short StartAxis_9030(ushort Board_NO, ushort Axis_No);                          // 轴开始运行,位置模式

        [DllImport("dfjzh9030dll.dll")]
        public static extern short StopAxis_9030(ushort Board_NO, ushort Axis_No);                           // 轴停止,按所设加速度减速停止

        [DllImport("dfjzh9030dll.dll")]
        public static extern short AbortAxis_9030(ushort Board_NO, ushort Axis_No);                          // 轴停止,在10毫秒之内减速停止

        [DllImport("dfjzh9030dll.dll")]
        public static extern short ReadAxisState_9030(ushort Board_NO, ushort Axis_No);                      // 读取轴的状态

        // 轴回Home点
        [DllImport("dfjzh9030dll.dll")]
        public static extern short GoHome_9030(ushort Board_NO, ushort Axis_No, Int32 goHomeVel, Int32 LeaveHomeVel, Int32 LeaveHomePos, Int32 LookZIndexVel, Int32 PulseNum, short Z_IndexFlag);

        [DllImport("dfjzh9030dll.dll")]
        public static extern short LookZIndex_9030(ushort Board_NO, ushort Axis_No, Int32 LookZIndexVel, Int32 PulseNum);       // 找一转脉冲(轴回Home点)

        // 读取轴的位置
        [DllImport("dfjzh9030dll.dll")]
        public static extern long ReadAxisPos_9030(ushort Board_NO, ushort AxisN0);

        /// <summary>
        /// 读取IO口
        /// </summary>
        /// <param name="Board_NO"></param>
        /// <param name="index">IO口索引，1-32</param>
        /// <returns></returns>
        [DllImport("dfjzh9030dll.dll")]
        public static extern short ReadIOBit_9030(ushort Board_NO, short index);
        // 读取控制卡最近一次错误号与功能号（GetErrorNo_9030，签名与 dfjzh9030dll.h 完全一致）
        [DllImport("dfjzh9030dll.dll")]
        public static extern short GetErrorNo_9030(ushort Board_NO, short CleanFlag, out uint ErrorNo, out uint FuncNo);
        // ---- DLL 搜索目录 ----
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool SetDllDirectory(string lpPathName);

        /// <summary>
        /// 在首次 P/Invoke 之前把 dfjzh9030dll.dll 所在目录加入 DLL 搜索路径，
        /// 避免依赖进程当前工作目录。目录不存在时静默忽略（保持默认搜索行为）。
        /// </summary>
        public static void ConfigureDllDirectory(string dllDir)
        {
            if (string.IsNullOrEmpty(dllDir)) return;
            try
            {
                if (System.IO.Directory.Exists(dllDir))
                    SetDllDirectory(dllDir);
            }
            catch
            {
                // 设置失败不阻断启动，交给默认 DLL 搜索
            }
        }
    }
}
