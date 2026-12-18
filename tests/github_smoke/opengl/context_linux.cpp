// A window of X11, its context made by GLX.

#include "context.hpp"

#include <GL/gl.h>
#include <GL/glx.h>
#include <X11/Xlib.h>

OpenGLContext makeOpenGLContext() {
  Display *display = XOpenDisplay(nullptr);
  if (display == nullptr) {
    return {{}, {}, "no X server (DISPLAY)"};
  }
  int attributes[] = {GLX_RGBA, GLX_DOUBLEBUFFER, None};
  XVisualInfo *visual = glXChooseVisual(display, DefaultScreen(display), attributes);
  if (visual == nullptr) {
    return {{}, {}, "the X server has no visual for OpenGL"};
  }
  const Window root = RootWindow(display, visual->screen);
  XSetWindowAttributes window{};
  window.colormap = XCreateColormap(display, root, visual->visual, AllocNone);
  const Window view = XCreateWindow(display, root, 0, 0, 320, 240, 0, visual->depth, InputOutput, visual->visual,
                                    CWColormap | CWBorderPixel, &window);
  XMapWindow(display, view);
  GLXContext context = glXCreateContext(display, visual, nullptr, True);
  if (context == nullptr || glXMakeCurrent(display, view, context) == False) {
    return {{}, {}, "GLX made no context"};
  }
  return {reinterpret_cast<const char *>(glGetString(GL_VERSION)),
          reinterpret_cast<const char *>(glGetString(GL_RENDERER)),
          {}};
}
