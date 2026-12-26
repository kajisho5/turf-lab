# JV-Link 速報系 0B12（その日の成績と払戻）を1日ぶん取る（32bit PowerShell / UTF-8 BOM付き）。Key: YYYYMMDD
param([Parameter(Mandatory = $true)][string]$Key, [Parameter(Mandatory = $true)][string]$Out, [string]$DataSpec = "0B12")
Add-Type -Language CSharp @"
using System;
using System.IO;
using System.Reflection;
using System.Text;
public class JvDay {
  public static void Run(string spec, string key, string outPath) {
    Type t = Type.GetTypeFromProgID("JVDTLab.JVLink");
    object o = Activator.CreateInstance(t);
    int rc = (int)t.InvokeMember("JVInit", BindingFlags.InvokeMethod, null, o, new object[] { "UNKNOWN" });
    Console.WriteLine("JVInit rc=" + rc);
    if (rc != 0) return;
    rc = (int)t.InvokeMember("JVRTOpen", BindingFlags.InvokeMethod, null, o, new object[] { spec, key });
    Console.WriteLine("JVRTOpen rc=" + rc);
    int n = 0, r = 0;
    if (rc == 0) using (var sw = new StreamWriter(outPath, false, Encoding.GetEncoding("shift_jis"))) {
      while (true) {
        object[] ra = new object[] { new string(' ', 60000), 60000, new string(' ', 512) };
        ParameterModifier pm = new ParameterModifier(3); pm[0] = true; pm[1] = true; pm[2] = true;
        r = (int)t.InvokeMember("JVRead", BindingFlags.InvokeMethod, null, o, ra, new ParameterModifier[] { pm }, null, null);
        if (r == 0) break;
        if (r == -1) continue;
        if (r < -1) break;
        sw.WriteLine(Convert.ToString(ra[0]).TrimEnd('\r', '\n', '\0')); n++;
      }
    }
    t.InvokeMember("JVClose", BindingFlags.InvokeMethod, null, o, null);
    Console.WriteLine("END read=" + r + " records=" + n);
  }
}
"@
[JvDay]::Run($DataSpec, $Key, $Out)
