NeonFPS v2 - Lightweight Windows 10 ETW FPS Overlay
===================================================

WHAT'S NEW IN V2
----------------
- Uses real-time Windows ETW (DXGI, D3D9, and DxgKrnl) to measure true
  frame-present FPS and 1% Low FPS across DirectX 9/10/11/12, OpenGL,
  Vulkan, browsers, and desktop apps (same kernel pipeline as PresentMon).
- Automatically tracks the active foreground game/window.
- NeonFPS.exe embeds a Windows UAC manifest so ETW starts automatically.

HOW TO BUILD (SINGLE CLICK)
---------------------------
1. Extract this ZIP folder anywhere on your PC.
2. Double-click:  BUILD_NEONFPS.bat

CONTROLS
--------
- Press F10 anywhere to show/hide the overlay.
- Right-click the NeonFPS tray icon to verify "Engine: ETW Live", switch
  corners, toggle CPU/RAM/GPU, uncheck Click-Through Mode to drag, or Exit.
- Settings save automatically to %APPDATA%\NeonFPS\config.json.
