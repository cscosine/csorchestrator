// Says the version of the OpenGL context the system gives, and ends.

#include "context.hpp"

#include <cstdlib>
#include <iostream>

int main() {
  const OpenGLContext context = makeOpenGLContext();
  if (!context.error.empty()) {
    std::cerr << "smokeOpenGL: " << context.error << std::endl;
    return 1;
  }
  std::cout << "smokeOpenGL: OpenGL " << context.version << ", " << context.renderer << std::endl;
  std::_Exit(0); // no teardown: the software OpenGL of Mesa can hang there on Windows
}
