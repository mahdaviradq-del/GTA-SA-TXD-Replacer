@echo off
powershell -NoProfile -ExecutionPolicy Bypass -Command "$sig='[DllImport(\"shell32.dll\")] public static extern void SHChangeNotify(int wEventId,int uFlags,IntPtr dwItem1,IntPtr dwItem2);'; Add-Type -MemberDefinition $sig -Name Shell32 -Namespace Native; [Native.Shell32]::SHChangeNotify(0x08000000,0, [IntPtr]::Zero,[IntPtr]::Zero)"
exit /b 0
