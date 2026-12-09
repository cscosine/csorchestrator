cs_add_library(smokeB STATIC)
cs_add_library(smokeB::smokeB ALIAS smokeB)

# PUBLIC: found again by the installed smokeBConfig.cmake (find_dependency)
cs_find_package(smokeB PUBLIC smokeA REQUIRED CONFIG)

cs_target_sources(smokeB PRIVATE smokeB.cpp PRIVATE_INSTALL smokeB.hpp)

cs_target_link_libraries(smokeB PUBLIC smokeA::smokeA smokeB::cscmake_base_include)

cs_install_target(smokeB COMPONENT smokeB DEFAULT)

cs_add_executable(smokeBTest)
cs_target_sources(smokeBTest PRIVATE test_smokeB.cpp)
cs_target_link_libraries(smokeBTest PRIVATE smokeB::smokeB)
add_test(NAME smokeBTest COMMAND smokeBTest)
