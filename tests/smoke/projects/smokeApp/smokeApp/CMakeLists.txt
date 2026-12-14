cs_add_executable(smokeApp)

cs_find_package(smokeApp PRIVATE smokeB REQUIRED CONFIG)

cs_target_sources(smokeApp PRIVATE main.cpp)

cs_target_link_libraries(smokeApp PRIVATE smokeB::smokeB)

cs_install_target(smokeApp COMPONENT smokeApp DEFAULT)

add_test(NAME smokeAppOutput COMMAND smokeApp)
set_tests_properties(smokeAppOutput PROPERTIES PASS_REGULAR_EXPRESSION "app\\(b\\(a\\)\\)")

# the application for a machine without the build: an archive of a release (tests/application/test_smoke_builds.py)
cs_deployment(app TARGETS smokeApp)
