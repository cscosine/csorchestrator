# The consumer of the GitHub smoke: built as a user of the packages just made builds it, alone on a clean machine
# (smoke_github.py).
#
# Layout standalone: its workspace, _csw, is filled by csorchestrator.
cmake_minimum_required(VERSION 3.31)
include(csCMakeSetup)
cs_macos_deployment_target(14.4)
project(smokeSample VERSION 1.0.0 LANGUAGES CXX)

include(csCMake)

cs_initialize_project(NAMESPACE smokeSample CXX_STANDARD 17 DEFAULT_CONFIG Release)

cs_add_executable(smokeSample)
cs_find_package(smokeSample PRIVATE fmt-eigen REQUIRED CONFIG)
cs_target_sources(smokeSample PRIVATE main.cpp)
cs_target_link_libraries(smokeSample PRIVATE fmt-eigen::fmt-eigen)

cs_deployment(sample TARGETS smokeSample)
