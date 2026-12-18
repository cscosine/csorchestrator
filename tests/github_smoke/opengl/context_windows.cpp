// A window never shown, its context made by WGL.

#include "context.hpp"

#define WIN32_LEAN_AND_MEAN
#include <windows.h>

// after windows.h, which it needs
#include <GL/gl.h>

namespace {

OpenGLContext failed(const std::string &what) {
  return {{}, {}, what + " failed, error " + std::to_string(GetLastError())};
}

} // namespace

OpenGLContext makeOpenGLContext() {
  const HWND window = CreateWindowExA(0, "STATIC", "smokeOpenGL", WS_OVERLAPPEDWINDOW, 0, 0, 320, 240, nullptr, nullptr,
                                      GetModuleHandleA(nullptr), nullptr);
  if (window == nullptr) {
    return failed("CreateWindowEx");
  }
  const HDC device = GetDC(window);
  if (device == nullptr) {
    return failed("GetDC");
  }
  PIXELFORMATDESCRIPTOR format{};
  format.nSize = sizeof(format);
  format.nVersion = 1;
  format.dwFlags = PFD_DRAW_TO_WINDOW | PFD_SUPPORT_OPENGL | PFD_DOUBLEBUFFER;
  format.iPixelType = PFD_TYPE_RGBA;
  format.cColorBits = 32;
  const int chosen = ChoosePixelFormat(device, &format);
  if (chosen == 0) {
    return failed("ChoosePixelFormat");
  }
  if (SetPixelFormat(device, chosen, &format) == FALSE) {
    return failed("SetPixelFormat");
  }
  const HGLRC context = wglCreateContext(device);
  if (context == nullptr) {
    return failed("wglCreateContext");
  }
  if (wglMakeCurrent(device, context) == FALSE) {
    return failed("wglMakeCurrent");
  }
  return {reinterpret_cast<const char *>(glGetString(GL_VERSION)),
          reinterpret_cast<const char *>(glGetString(GL_RENDERER)),
          {}};
}
