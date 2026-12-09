cs_add_library(smokeA STATIC)
cs_add_library(smokeA::smokeA ALIAS smokeA)

cs_target_sources(smokeA PRIVATE smokeA.cpp PRIVATE_INSTALL smokeA.hpp)

cs_target_link_libraries(smokeA PUBLIC smokeA::cscmake_base_include)

cs_install_target(smokeA COMPONENT smokeA DEFAULT)

cs_add_executable(smokeATest)
cs_target_sources(smokeATest PRIVATE test_smokeA.cpp)
cs_target_link_libraries(smokeATest PRIVATE smokeA::smokeA)
add_test(NAME smokeATest COMMAND smokeATest)
