// 9030 桥接回零路径定向回归（模拟驱动，不接触真实硬件）。
// 编译：csc /nologo /platform:x86 /target:exe /out:<bin> SimulatedNative9030.cs HomeSimTest.cs <TurntableController.cs>
// 场景：启动稍迟 / 卡无响应单发(-4) / 运动停滞 / 退让未启动 / 退让停滞 / 退让异常停止 / 探测段异常停止 / 正常命中 / 开关粘滞 / 运动中取消。
using System;
using System.Collections.Generic;
using System.Threading;
using System.Diagnostics;

namespace SimLIBS.StageBridge
{
    internal static class HomeSimTest
    {
        private static int _passed;
        private static int _failed;

        private static void Check(bool ok, string name, string detail)
        {
            if (ok) { _passed++; Console.WriteLine("[PASS] " + name); }
            else { _failed++; Console.WriteLine("[FAIL] " + name + " :: " + detail); }
        }

        private static Dictionary<string, object> WaitHome(TurntableController c, int timeoutMs)
        {
            var sw = System.Diagnostics.Stopwatch.StartNew();
            while (sw.ElapsedMilliseconds < timeoutMs)
            {
                var s = c.ReadStatus();
                if (!(bool)s["homing"]) return s;
                Thread.Sleep(50);
            }
            throw new TimeoutException("回零未在 " + timeoutMs + "ms 内结束");
        }

        private static void ScenarioSlowStart()
        {
            Console.WriteLine("== 场景1 启动稍迟（StartAxis 后 400ms 才进入 state=1）==");
            Native9030.ResetScenario();
            Native9030.StartupDelayMs = 400;
            Native9030.SetAxisPosMm(1, 30);
            var c = new TurntableController();
            string initErr = c.Init();
            Check(initErr == null, "初始化", initErr ?? "ok");
            string homeErr = c.Home("y");
            var s = WaitHome(c, 60000);
            string err = s["home_error"] as string;
            Check(homeErr == null && string.IsNullOrEmpty(err), "启动稍迟不再误报零位移", "home_error=" + err);
            Check(s["home_diag"] != null, "启动稍迟记录诊断", "home_diag 为空");
            Check(((string)s["home_diag"]).Contains("回零完成"), "启动稍迟回零完成", "home_diag=" + s["home_diag"]);
            double y = Convert.ToDouble(s["y_pos"]);
            Check(Math.Abs(y) < 0.5, "启动稍迟位置归零", "y_pos=" + y);
            c.Exit();
        }

        private static void ScenarioNoStartSingleIssue()
        {
            Console.WriteLine("== 场景2a 卡无响应：StartAxis 调用次数恰为 1 ==");
            Native9030.ResetScenario();
            Native9030.StallState = -4;
            Native9030.SetAxisPosMm(1, 30);
            var c = new TurntableController();
            c.Init();
            c.Home("y");
            var s = WaitHome(c, 60000);
            string err = s["home_error"] as string;
            Check(Native9030.StartAxisCallCount == 1, "从不启动时 StartAxis 恰调用 1 次", "count=" + Native9030.StartAxisCallCount);
            Check(!string.IsNullOrEmpty(err), "卡无响应应报错", "home_error=" + err);
            Check(err != null && err.Contains("state=-4"), "报错保留动作前原始 state=-4", "err=" + err);
            Check(s["home_diag"] != null, "卡无响应记录诊断", "home_diag 为空");
            Check(err != null && err.Contains("io=0"), "报错保留动作前原始 io=0", "err=" + err);
            Check(err != null && err.Contains("未盲目重发"), "报错声明未盲目重发", "err=" + err);
            Check(!(bool)s["home_completed"], "卡无响应不得误报回零成功", "home_completed=true");
            Check(Native9030.LimitConfigEnabled(1), "失败后限位保护恢复", "Y 限位配置仍为关闭");
            c.Exit();
        }

        private static void ScenarioMotionStall()
        {
            Console.WriteLine("== 场景2b state=1 位置不动：有限时间内安全终止 ==");
            Native9030.ResetScenario();
            Native9030.FreezeMotion = true;
            Native9030.SetAxisPosMm(1, 30);
            var c = new TurntableController();
            c.Init();
            var sw = System.Diagnostics.Stopwatch.StartNew();
            c.Home("y");
            var s = WaitHome(c, 30000);
            string err = s["home_error"] as string;
            Check(sw.ElapsedMilliseconds < 30000, "停滞在有限时间内终止", "耗时 " + sw.ElapsedMilliseconds + "ms");
            Check(!string.IsNullOrEmpty(err), "停滞应报错", "home_error=" + err);
            Check(err != null && err.Contains("运动停滞"), "报错为运动停滞", "err=" + err);
            Check(!(bool)s["home_completed"], "停滞不得误报回零成功", "home_completed=true");
            Check(Native9030.LimitConfigEnabled(1), "停滞后限位保护恢复", "Y 限位配置仍为关闭");
            c.Exit();
        }

        private static void ScenarioEscapeBlocked()
        {
            Console.WriteLine("== 场景2c 退让未启动：不得误设零 ==");
            Native9030.ResetScenario();
            Native9030.BlockStartAfterNegHit = true;
            Native9030.SetAxisPosMm(1, 25);
            var c = new TurntableController();
            c.Init();
            c.Home("y");
            var s = WaitHome(c, 60000);
            string err = s["home_error"] as string;
            Check(Native9030.StartAxisCallCount == 2, "退让未启动 StartAxis 恰调用 2 次（探测1+退让1）", "count=" + Native9030.StartAxisCallCount);
            Check(err != null && err.Contains("退让") && err.Contains("无启动"), "退让未启动应报错", "err=" + err);
            Check(!(bool)s["home_completed"], "退让未启动不得误报回零成功", "home_completed=true");
            Check(Native9030.LimitConfigEnabled(1), "退让失败后限位保护恢复", "Y 限位配置仍为关闭");
            c.Exit();
        }

        private static void ScenarioEscapeStall()
        {
            Console.WriteLine("== 场景2d 退让启动后停滞：有限时间内安全终止 ==");
            Native9030.ResetScenario();
            Native9030.FreezeAfterNegHit = true;
            Native9030.SetAxisPosMm(1, 25);
            var c = new TurntableController();
            c.Init();
            var sw = System.Diagnostics.Stopwatch.StartNew();
            c.Home("y");
            var s = WaitHome(c, 30000);
            string err = s["home_error"] as string;
            Check(sw.ElapsedMilliseconds < 30000, "退让停滞在有限时间内终止", "耗时 " + sw.ElapsedMilliseconds + "ms");
            Check(err != null && err.Contains("退让停滞"), "退让停滞应报错", "err=" + err);
            Check(!(bool)s["home_completed"], "退让停滞不得误报回零成功", "home_completed=true");
            Check(Native9030.LimitConfigEnabled(1), "退让停滞后限位保护恢复", "Y 限位配置仍为关闭");
            c.Exit();
        }

        private static void ScenarioEscapeAbnormalIo()
        {
            Console.WriteLine("== 场景8 退让完成但 IO 返回异常值 ==");
            Native9030.ResetScenario();
            Native9030.AbnormalIoAfterNegHit = true;
            Native9030.SetAxisPosMm(1, 25);
            var c = new TurntableController();
            c.Init();
            c.Home("y");
            var s = WaitHome(c, 60000);
            string err = s["home_error"] as string;
            Check(err != null && err.Contains("IO 读数异常"), "退让后 IO 异常应报错", "err=" + err);
            Check(err != null && err.Contains("IO=-1"), "报错保留异常 IO=-1", "err=" + err);
            Check(!(bool)s["home_completed"], "退让后 IO 异常不得误报回零成功", "home_completed=true");
            Check(Native9030.LimitConfigEnabled(1), "退让后 IO 异常后限位保护恢复", "Y 限位配置仍为关闭");
            c.Exit();
        }

        private static void ScenarioEscapeAbnormalStop()
        {
            Console.WriteLine("== 场景6 退让有效位移后非正常停止 ==");
            Native9030.ResetScenario();
            Native9030.AbnormalStopState = -4;
            Native9030.AbnormalStopAfterMm = 0.2;
            Native9030.SetAxisPosMm(1, 25);
            var c = new TurntableController();
            c.Init();
            c.Home("y");
            var s = WaitHome(c, 60000);
            string err = s["home_error"] as string;
            Check(err != null && err.Contains("异常停止"), "退让异常停止应报错", "err=" + err);
            Check(err != null && err.Contains("state=-4"), "报错保留异常 state=-4", "err=" + err);
            Check(!(bool)s["home_completed"], "退让异常停止不得误报回零成功", "home_completed=true");
            Check(Native9030.LimitConfigEnabled(1), "退让异常停止后限位保护恢复", "Y 限位配置仍为关闭");
            c.Exit();
        }

        private static void ScenarioSeekAbnormalStop()
        {
            Console.WriteLine("== 场景7 探测段有效位移后非正常停止 ==");
            Native9030.ResetScenario();
            Native9030.AbnormalStopState = -4;
            Native9030.AbnormalStopAfterMm = 5;
            Native9030.SetAxisPosMm(1, 30);
            var c = new TurntableController();
            c.Init();
            c.Home("y");
            var s = WaitHome(c, 60000);
            string err = s["home_error"] as string;
            Check(err != null && err.Contains("异常停止"), "探测段异常停止应报错", "err=" + err);
            Check(err != null && err.Contains("state=-4"), "报错保留异常 state=-4", "err=" + err);
            Check(!(bool)s["home_completed"], "探测段异常停止不得误报回零成功", "home_completed=true");
            Check(Native9030.LimitConfigEnabled(1), "探测段异常停止后限位保护恢复", "Y 限位配置仍为关闭");
            c.Exit();
        }

        private static void ScenarioNormalHit()
        {
            Console.WriteLine("== 场景3 正常命中负限位 ==");
            Native9030.ResetScenario();
            Native9030.SetAxisPosMm(1, 25);
            var c = new TurntableController();
            c.Init();
            c.Home("y");
            var s = WaitHome(c, 60000);
            string err = s["home_error"] as string;
            Check(string.IsNullOrEmpty(err), "正常命中无错误", "home_error=" + err);
            Check(s["home_diag"] != null && ((string)s["home_diag"]).Contains("启动确认"), "正常命中记录启动确认", "home_diag=" + s["home_diag"]);
            double y = Convert.ToDouble(s["y_pos"]);
            Check(Math.Abs(y) < 0.5, "正常命中位置归零", "y_pos=" + y);
            Check(((string)s["home_diag"]).Contains("回零完成"), "正常命中回零完成", "home_diag=" + s["home_diag"]);
            Check(Native9030.LimitConfigEnabled(1), "结束后限位保护恢复", "Y 限位配置关闭");
            c.Exit();
        }

        private static void ScenarioStickyLimit()
        {
            Console.WriteLine("== 场景4 负限位开关粘滞（脱不开）==");
            Native9030.ResetScenario();
            Native9030.StickyNeg = true;
            Native9030.SetAxisPosMm(1, 25);
            var c = new TurntableController();
            c.Init();
            c.Home("y");
            var s = WaitHome(c, 60000);
            string err = s["home_error"] as string;
            Check(err != null && err.Contains("仍未脱离"), "粘滞应报错且不误报成功", "err=" + err);
            Check(!(bool)s["home_completed"], "粘滞不得误报回零成功", "home_completed=true");
            Check(Native9030.LimitConfigEnabled(1), "失败后限位保护恢复（不遗留限位关闭）", "Y 限位配置仍为关闭");
            c.Exit();
        }

        private static void ScenarioCancel()
        {
            Console.WriteLine("== 场景5 回零途中取消 ==");
            Native9030.ResetScenario();
            Native9030.SetAxisPosMm(1, 30);
            var c = new TurntableController();
            c.Init();
            c.Home("y");
            Thread.Sleep(300);
            try { c.Stop(); } catch (Exception ex) { Check(false, "取消应安全返回", ex.Message); return; }
            var s = WaitHome(c, 10000);
            string err = s["home_error"] as string;
            Check(string.IsNullOrEmpty(err) || err.IndexOf("停止") >= 0, "取消不误报探测错误", "err=" + err);
            Check(!(bool)s["home_completed"], "取消不得误报回零成功", "home_completed=true");
            double y = Convert.ToDouble(s["y_pos"]);
            Check(Math.Abs(y) > 1.0, "取消后不得误置零", "y_pos=" + y);
            Check(Native9030.LimitConfigEnabled(1), "取消后限位保护恢复", "Y 限位配置关闭");
            c.Exit();
        }

        // 场景9：运动中触发双轴回零，真实 9030 的 AbortSettleMs=20（state=-4 / Error 20）。
        private static void ScenarioHomeDuringMotion()
        {
            Console.WriteLine("== 场景9 运动中触发双轴回零 + AbortSettleMs=20 (state=-4 / Error 20) ==");
            Native9030.ResetScenario();
            Native9030.AbortSettleMs = 20;
            Native9030.SetAxisPosMm(0, 30);
            Native9030.SetAxisPosMm(1, 30);
            var c = new TurntableController();
            c.Init();
            c.MoveAxis(0, 10);          // 让 X 轴运动中
            Thread.Sleep(60);           // 确保 X state=1
            Check(Native9030.ReadAxisState_9030(0, 0) == 1, "X 轴运动中 state=1", "state=" + Native9030.ReadAxisState_9030(0, 0));
            string homeErr = c.Home("both");
            var s = WaitHome(c, 60000);
            string err = s["home_error"] as string;
            Check(homeErr == null, "运动中回零入口不返回错误", "home=" + homeErr);
            Check(string.IsNullOrEmpty(err), "运动中回零不误报 state=-4", "home_error=" + err);
            Check(err == null || !err.Contains("异常停止"), "不误报异常停止", "err=" + err);
            Check((bool)s["home_completed"], "双轴回零成功", "home_completed=false");
            double x = Convert.ToDouble(s["x_pos"]);
            double y = Convert.ToDouble(s["y_pos"]);
            Check(Math.Abs(x) < 0.5 && Math.Abs(y) < 0.5, "双轴位置归零", "x=" + x + " y=" + y);
            c.Exit();
        }

        // 场景10：静止空闲态双轴回零，入口不得无端调用 AbortAxis。
        private static void ScenarioIdleHomeNoAbort()
        {
            Console.WriteLine("== 场景10 静止空闲态双轴回零不无端调用 AbortAxis ==");
            Native9030.ResetScenario();
            Native9030.SetAxisPosMm(0, 30);
            Native9030.SetAxisPosMm(1, 30);
            var c = new TurntableController();
            c.Init();
            Check(Native9030.ReadAxisState_9030(0, 0) == 0 && Native9030.ReadAxisState_9030(0, 1) == 0, "静止空闲 state=0", "state!=0");
            c.Home("both");
            Check(Native9030.AbortAxisCallCount == 0, "静止空闲回零入口未调用 AbortAxis", "count=" + Native9030.AbortAxisCallCount);
            var s = WaitHome(c, 60000);
            Check((bool)s["home_completed"], "静止空闲双轴回零成功", "home_completed=false");
            double x = Convert.ToDouble(s["x_pos"]);
            double y = Convert.ToDouble(s["y_pos"]);
            Check(Math.Abs(x) < 0.5 && Math.Abs(y) < 0.5, "静止空闲双轴位置归零", "x=" + x + " y=" + y);
            c.Exit();
        }

        // 场景11：脚本 HOMEX 在软限位 [0,40] 下不被软限位看门狗误急停。
        private static void ScenarioScriptHomeExemptSoftLimit()
        {
            Console.WriteLine("== 场景11 脚本 HOMEX 在软限位下不被软限位看门狗误急停 ==");
            Native9030.ResetScenario();
            Native9030.SetAxisPosMm(0, 0.5);
            Native9030.SetAxisPosMm(1, 30);
            var c = new TurntableController();
            c.Init();
            c.SetSoftLimits(true, 0, 40, 0, 40);
            string err = c.ExecScript(new[] { "HOMEX" });
            Check(err == null, "脚本启动无错误", "err=" + err);
            var sw = Stopwatch.StartNew();
            while (c.ReadStatus()["script_running"] as bool? != false && sw.ElapsedMilliseconds < 60000) Thread.Sleep(50);
            var s = c.ReadStatus();
            string scriptErr = s["script_error"] as string;
            Check(string.IsNullOrEmpty(scriptErr), "script_error 为空", "script_error=" + scriptErr);
            Check(!(bool)s["soft_limit_tripped"], "软限位未误触发", "tripped=true");
            double x = Convert.ToDouble(s["x_pos"]);
            Check(Math.Abs(x) < 0.5, "X 归零", "x=" + x);
            c.Exit();
        }

        // 场景12：回零途中 Stop() + AbortSettleMs=15（state=-4），不误报异常停止。
        private static void ScenarioStopDuringHomeAbortSettle()
        {
            Console.WriteLine("== 场景12 回零途中 Stop() + AbortSettleMs=15 (state=-4) ==");
            Native9030.ResetScenario();
            Native9030.AbortSettleMs = 15;
            Native9030.SetAxisPosMm(0, 30);
            Native9030.SetAxisPosMm(1, 30);
            var c = new TurntableController();
            c.Init();
            c.Home("both");
            Thread.Sleep(300);   // 让回零进入探测段
            try { c.Stop(); }
            catch (Exception ex) { Check(false, "Stop 安全返回", ex.Message); c.Exit(); return; }
            var s = WaitHome(c, 10000);
            string err = s["home_error"] as string;
            Check(string.IsNullOrEmpty(err), "回零途中停止不误报异常停止", "home_error=" + err);
            Check(err == null || !err.Contains("异常停止"), "不误报异常停止", "err=" + err);
            Check(err == null || !err.Contains("state=-4"), "不误报 state=-4", "err=" + err);
            Check(!(bool)s["home_completed"], "停止后回零未完成", "home_completed=true");
            Check(Native9030.LimitConfigEnabled(0) && Native9030.LimitConfigEnabled(1), "停止后限位恢复", "限位未恢复");
            c.Exit();
        }

        private static int Main()
        {
            Run("场景1 启动稍迟", ScenarioSlowStart);
            Run("场景2a 卡无响应/单发", ScenarioNoStartSingleIssue);
            Run("场景2b 运动停滞", ScenarioMotionStall);
            Run("场景2c 退让未启动", ScenarioEscapeBlocked);
            Run("场景2d 退让停滞", ScenarioEscapeStall);
            Run("场景8 退让后 IO 异常", ScenarioEscapeAbnormalIo);
            Run("场景6 退让异常停止", ScenarioEscapeAbnormalStop);
            Run("场景7 探测段异常停止", ScenarioSeekAbnormalStop);
            Run("场景3 正常命中", ScenarioNormalHit);
            Run("场景4 开关粘滞", ScenarioStickyLimit);
            Run("场景5 运动中取消", ScenarioCancel);
            Run("场景9 运动中触发双轴回零 + AbortSettleMs=20", ScenarioHomeDuringMotion);
            Run("场景10 静止空闲回零不无端 AbortAxis", ScenarioIdleHomeNoAbort);
            Run("场景11 脚本 HOMEX 不被软限位误急停", ScenarioScriptHomeExemptSoftLimit);
            Run("场景12 回零途中 Stop + AbortSettleMs=15", ScenarioStopDuringHomeAbortSettle);
            Console.WriteLine("RESULT pass=" + _passed + " fail=" + _failed);
            return _failed == 0 ? 0 : 1;
        }

        private static void Run(string name, Action scenario)
        {
            try { scenario(); }
            catch (Exception ex)
            {
                _failed++;
                Console.WriteLine("[FAIL] " + name + " 抛异常 " + ex.GetType().FullName + " : " + ex.Message);
                Console.WriteLine("  at " + (ex.StackTrace ?? "").Split('\n')[0]);
            }
        }
    }
}
