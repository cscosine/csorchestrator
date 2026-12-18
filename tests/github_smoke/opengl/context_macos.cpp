// A context of CGL, with no window: one needs Objective-C.

#define GL_SILENCE_DEPRECATION

#include "context.hpp"

#include <OpenGL/OpenGL.h>
#include <OpenGL/gl3.h>

OpenGLContext makeOpenGLContext() {
  const CGLPixelFormatAttribute attributes[] = {kCGLPFAOpenGLProfile,
                                                static_cast<CGLPixelFormatAttribute>(kCGLOGLPVersion_3_2_Core),
                                                kCGLPFAAllowOfflineRenderers, static_cast<CGLPixelFormatAttribute>(0)};
  CGLPixelFormatObj format = nullptr;
  GLint found = 0;
  CGLError error = CGLChoosePixelFormat(attributes, &format, &found);
  if (error == kCGLNoError && format == nullptr) {
    return {{}, {}, "no pixel format of OpenGL 3.2 or later"};
  }
  CGLContextObj context = nullptr;
  if (error == kCGLNoError) {
    error = CGLCreateContext(format, nullptr, &context);
  }
  if (error == kCGLNoError) {
    error = CGLSetCurrentContext(context);
  }
  if (error != kCGLNoError) {
    return {{}, {}, std::string("CGL: ") + CGLErrorString(error)};
  }
  return {reinterpret_cast<const char *>(glGetString(GL_VERSION)),
          reinterpret_cast<const char *>(glGetString(GL_RENDERER)),
          {}};
}
