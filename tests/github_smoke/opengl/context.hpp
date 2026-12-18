#pragma once

#include <string>

struct OpenGLContext {
  std::string version;  ///< What OpenGL says of itself, e.g. "4.5 (Compatibility Profile) Mesa 23.2.1".
  std::string renderer; ///< What draws, e.g. "llvmpipe".
  std::string error;    ///< Why there is no context; empty: there is one.
};

/// Makes an OpenGL context as the system does it, with no library in between, and asks it what it is. The context stays
/// until the program ends.
OpenGLContext makeOpenGLContext();
