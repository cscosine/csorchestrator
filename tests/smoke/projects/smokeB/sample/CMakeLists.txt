# the sample of smokeB: a project of its own (csCMake's standalone layout), built by csorchestrator as a user of the
# package builds it (tests/application/test_smoke_consumer.py); smokeB does not add it
cmake_minimum_required(VERSION 3.31)
project(smokeSample VERSION 1.0.0 LANGUAGES CXX)

include(csCMake)

cs_initialize_project(NAMESPACE smokeSample CXX_STANDARD 17 DEFAULT_CONFIG Release)

cs_add_executable(smokeSample)
cs_find_package(smokeSample PRIVATE smokeB REQUIRED CONFIG)
# of the system: somebody has to say it
cs_find_package(smokeSample PRIVATE ZLIB REQUIRED)
cs_target_sources(smokeSample PRIVATE main.cpp)
cs_target_link_libraries(smokeSample PRIVATE smokeB::smokeB ZLIB::ZLIB)

cs_deployment(sample TARGETS smokeSample)
