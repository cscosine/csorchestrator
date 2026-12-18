# The application of the GitHub smoke: the version of the system's OpenGL, asked by a shared library of its own. Its
# deployment is started by the smoke tests, where it was built and on a clean machine.
#
# Layout env: its workspace and csCMake are named by who builds it (smoke_github.py).
cmake_minimum_required(VERSION 3.31)
include(csCMakeSetup)
cs_macos_deployment_target(14.4)
project(smokeOpenGL VERSION 1.0.0 LANGUAGES CXX)

include(csCMake)

cs_initialize_project(NAMESPACE smokeOpenGL CXX_STANDARD 17 DEFAULT_CONFIG Release)

# Windows: export every symbol of the DLL (no export macros in the sources)
set(CMAKE_WINDOWS_EXPORT_ALL_SYMBOLS ON)

cs_add_library(context SHARED)
cs_find_package(context PRIVATE OpenGL REQUIRED)
cs_target_link_libraries(context PRIVATE OpenGL::GL)
if(WIN32)
  cs_target_sources(context PRIVATE context.hpp context_windows.cpp)
  cs_target_link_libraries(context PRIVATE gdi32 user32)
elseif(APPLE)
  cs_target_sources(context PRIVATE context.hpp context_macos.cpp)
else()
  cs_target_sources(context PRIVATE context.hpp context_linux.cpp)
  cs_find_package(context PRIVATE X11 REQUIRED)
  cs_target_link_libraries(context PRIVATE X11::X11)
endif()

cs_add_executable(smokeOpenGL)
cs_target_sources(smokeOpenGL PRIVATE main.cpp)
cs_target_link_libraries(smokeOpenGL PRIVATE context)

cs_deployment(opengl TARGETS smokeOpenGL)
