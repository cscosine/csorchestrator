# smoke project of csorchestrator: a library
#
# Flat layout: one project() named like the package (= namespace = folder name, found by find_package in
# <workspace>/install/<variant>/smokeA); csCMake's src layout (the project in <workspace>/src/smokeA).
cmake_minimum_required(VERSION 3.31)
project(smokeA VERSION 1.0.0 LANGUAGES CXX)

include(csCMake)

cs_initialize_project(
  NAMESPACE smokeA
  CXX_STANDARD 17
  DEFAULT_CONFIG Debug Release Paranoid
  DEFAULT_CONFIG_MAPPED RelWithDebInfo
  MAPPED_TO "RelWithDebInfo,Release,"
)

add_subdirectory(smokeA)
