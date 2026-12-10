// run-agent.exe 的源码：把 argv 原样转交给 `python -m dsh_mini.headless`。
//
// 为什么不用批处理：cmd.exe 会把 %* 再解析一遍，题目里只要出现 " & ^ % 之类的
// 字符就会被改写（评测平台的题目里带引号，实测会被塞进反斜杠）。.exe 拿到的是
// Windows 已经解析好的 argv，这里按 Windows 规则重新加引号，一个字都不会错。
//
// 编译（见 scripts/build_agent_launcher.cmd）：
//   csc /nologo /optimize+ /out:run-agent.exe scripts\agent_launcher.cs

using System;
using System.Diagnostics;
using System.IO;
using System.Text;

internal static class Program
{
    private static int Main(string[] args)
    {
        string dir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
        string python = FindPython(dir);
        string srcDir = Path.Combine(dir, "src");

        StringBuilder command = new StringBuilder("-m dsh_mini.headless");
        foreach (string arg in args)
        {
            command.Append(' ').Append(Quote(arg));
        }

        ProcessStartInfo psi = new ProcessStartInfo();
        psi.FileName = python;
        psi.Arguments = command.ToString();
        psi.WorkingDirectory = dir;
        psi.UseShellExecute = false;   // 关键：子进程直接继承 stdin/stdout/stderr
        // 平台把工作目录设成这一题的临时目录：记住它，轨迹和附件都往那儿写
        // （WorkingDirectory 被改成仓库根目录后，光靠 %CD% 就拿不回来了）
        psi.EnvironmentVariables["DSH_AGENT_CWD"] = Environment.CurrentDirectory;
        psi.EnvironmentVariables["PYTHONUTF8"] = "1";
        psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
        string inherited = Environment.GetEnvironmentVariable("PYTHONPATH");
        psi.EnvironmentVariables["PYTHONPATH"] =
            string.IsNullOrEmpty(inherited) ? srcDir : srcDir + Path.PathSeparator + inherited;

        try
        {
            using (Process child = Process.Start(psi))
            {
                child.WaitForExit();
                return child.ExitCode;
            }
        }
        catch (Exception exc)
        {
            Console.Error.WriteLine("[run-agent] 启动 python 失败：" + exc.Message);
            return 127;
        }
    }

    // 按 Windows 命令行规则给单个参数加引号（反斜杠只在引号前才需要翻倍）
    private static string Quote(string arg)
    {
        if (arg.Length == 0)
        {
            return "\"\"";
        }
        if (arg.IndexOfAny(new char[] { ' ', '\t', '\n', '\v', '"' }) < 0)
        {
            return arg;
        }

        StringBuilder quoted = new StringBuilder();
        quoted.Append('"');
        int backslashes = 0;
        foreach (char ch in arg)
        {
            if (ch == '\\')
            {
                backslashes++;
                continue;
            }
            if (ch == '"')
            {
                quoted.Append('\\', backslashes * 2 + 1).Append('"');
                backslashes = 0;
                continue;
            }
            if (backslashes > 0)
            {
                quoted.Append('\\', backslashes);
                backslashes = 0;
            }
            quoted.Append(ch);
        }
        if (backslashes > 0)
        {
            quoted.Append('\\', backslashes * 2);
        }
        quoted.Append('"');
        return quoted.ToString();
    }

    private static string FindPython(string dir)
    {
        string configured = Environment.GetEnvironmentVariable("DSH_AGENT_PYTHON");
        if (!string.IsNullOrEmpty(configured) && File.Exists(configured))
        {
            return configured;
        }

        string localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string[] candidates = new string[]
        {
            Path.Combine(dir, ".venv", "Scripts", "python.exe"),
            Path.Combine(dir, "venv", "Scripts", "python.exe"),
            Path.Combine(localAppData, "Programs", "Python", "Python313", "python.exe"),
            Path.Combine(localAppData, "Programs", "Python", "Python312", "python.exe"),
            Path.Combine(localAppData, "Programs", "Python", "Python311", "python.exe"),
            @"C:\Python313\python.exe",
            @"C:\Python312\python.exe",
            @"C:\Python311\python.exe",
        };
        foreach (string candidate in candidates)
        {
            if (File.Exists(candidate))
            {
                return candidate;
            }
        }
        return "python"; // 交给 PATH
    }
}
