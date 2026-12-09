# smoke project of csorchestrator: an application using smokeB
#
# Flat layout: one project() named like the package (= namespace = folder name, found by find_package in
# <workspace>/install/<variant>/smokeApp); csCMake's src layout (the project in <workspace>/src/smokeApp).
cmake_minimum_required(VERSION 3.31)
project(smokeApp VERSION 1.0.0 LANGUAGES CXX)

include(csCMake)

cs_initialize_project(
  NAMESPACE smokeApp
  CXX_STANDARD 17
  DEFAULT_CONFIG Debug Release Paranoid
  DEFAULT_CONFIG_MAPPED RelWithDebInfo
  MAPPED_TO "RelWithDebInfo,Release,"
)

add_subdirectory(smokeApp)
