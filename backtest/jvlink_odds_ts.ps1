# JV-Link 速報系の時系列オッズ（0B41=単複枠）を、レースごとに取って1つのファイルへ足していく（32bit PowerShell / UTF-8 BOM付き）
# Keys: 1行に1つ、YYYYMMDD+場(2)+R(2) の12桁と、空白のあとに発走時刻 HHMM。
# 残すのは 発走30・10・5・2分前に見えていた最後のオッズと、確定（無ければ最終）の5行だけ。行の頭に T30 / T10 / T05 / T02 / FIN を付ける。
# C ドライブの空きが 2GB を切ったら止まる。Out に書いた分は <Out>.done に残し、次に動かした時は続きから
param(
  [Parameter(Mandatory = $true)][string]$Keys,
  [Parameter(Mandatory = $true)][string]$Out,
  [string]$DataSpec = "0B41",
  [int]$Size = 60000
)
Add-Type -Language CSharp @"
using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Text;

public class JvTs {
  public static void Run(string spec, string keys, string outPath, int size) {
    Type t = Type.GetTypeFromProgID("JVDTLab.JVLink");
    object o = Activator.CreateInstance(t);
    int rc = (int)t.InvokeMember("JVInit", BindingFlags.InvokeMethod, null, o, new object[] { "UNKNOWN" });
    Console.WriteLine("JVInit rc=" + rc);
    if (rc != 0) return;
    var sjis = Encoding.GetEncoding("shift_jis");
    string donePath = outPath + ".done";
    var done = new HashSet<string>();
    if (File.Exists(donePath)) foreach (var l in File.ReadAllLines(donePath)) done.Add(l.Split(' ')[0]);
    string blank = new string(' ', size), blank2 = new string(' ', 512); var wo = new System.Diagnostics.Stopwatch(); var wr = new System.Diagnostics.Stopwatch();
    int i = 0; var t0 = DateTime.Now; long bytes = 0; int bad = 0;
    using (var sw = new StreamWriter(outPath, true, sjis))
    using (var dw = new StreamWriter(donePath, true))
    foreach (var raw in File.ReadAllLines(keys)) {
      var kv = raw.Trim().Split(' '); string key = kv[0];
      if (key == "" || done.Contains(key)) continue;
      i++;
      if (new DriveInfo("C").AvailableFreeSpace < 2147483648L) { Console.WriteLine("stop: less than 2GB free on C"); break; }
      int post = int.Parse(kv[1].Substring(0, 2)) * 60 + int.Parse(kv[1].Substring(2, 2));
      int[] before = new int[] { 30, 10, 5, 2 }; string[] limit = new string[4]; string[] keep = new string[4]; string fin = null, fin3 = null;
      for (int j = 0; j < 4; j++) { int m = post - before[j]; limit[j] = key.Substring(4, 4) + (m / 60).ToString("00") + (m % 60).ToString("00"); }
      wo.Start(); rc = (int)t.InvokeMember("JVRTOpen", BindingFlags.InvokeMethod, null, o, new object[] { spec, key }); wo.Stop(); wr.Start();
      int n = 0; int r = 0; string first = "", last = "";
      if (rc == 0) {
        while (true) {
          object[] ra = new object[] { blank, size, blank2 };
          ParameterModifier pm = new ParameterModifier(3); pm[0] = true; pm[1] = true; pm[2] = true;
          r = (int)t.InvokeMember("JVRead", BindingFlags.InvokeMethod, null, o, ra, new ParameterModifier[] { pm }, null, null);
          if (r == 0) break;
          if (r == -1) continue;
          if (r < -1) break;
          string line = Convert.ToString(ra[0]).TrimEnd('\r', '\n', '\0');
          if (line.Length < 40) continue;
          n++; bytes += line.Length;
          string cut = line.Length > 603 ? line.Substring(0, 603) : line; char kind = line[2];
          if (kind == '1' || kind == '2') { string ts = line.Substring(27, 8); for (int j = 0; j < 4; j++) if (string.CompareOrdinal(ts, limit[j]) <= 0) keep[j] = cut; }
          else if (kind == '4') fin = cut; else if (kind == '3') fin3 = cut;
          string at = line.Substring(27, 8); if (first == "") first = at; last = at;
        }
      }
      wr.Stop();
      if (rc == 0 && r == 0) {
        for (int j = 0; j < 4; j++) if (keep[j] != null) sw.WriteLine("T" + before[j].ToString("00") + " " + keep[j]);
        if (fin != null || fin3 != null) sw.WriteLine("FIN " + (fin ?? fin3));
      }
      t.InvokeMember("JVClose", BindingFlags.InvokeMethod, null, o, null);
      // -1 はデータ無し。それ以外の失敗は done に入れず、次の回でやり直す
      if (rc == 0 && r == 0 || rc == -1) { dw.WriteLine(key + " " + rc + " " + n); bad = 0; } else bad++;
      if (i <= 20 || i % 200 == 0) { sw.Flush(); dw.Flush(); Console.WriteLine(key + " open=" + rc + " read=" + r + " records=" + n + " " + first + ".." + last + "  total " + bytes / 1048576 + "MB " + (int)(DateTime.Now - t0).TotalSeconds + "s"); }
      if (bad >= 20) { Console.WriteLine("stop: 20 errors in a row"); break; }
    }
    Console.WriteLine("open=" + wo.ElapsedMilliseconds + "ms read=" + wr.ElapsedMilliseconds + "ms END races=" + i + " sec=" + (int)(DateTime.Now - t0).TotalSeconds);
  }
}
"@
[JvTs]::Run($DataSpec, $Keys, $Out, $Size)
