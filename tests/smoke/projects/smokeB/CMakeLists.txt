# smoke project of csorchestrator: a library using smokeA
#
# Flat layout: one project() named like the package (= namespace = folder name, found by find_package in
# <workspace>/install/<variant>/smokeB); csCMake's src layout (the project in <workspace>/src/smokeB).
cmake_minimum_required(VERSION 3.31)
project(smokeB VERSION 1.0.0 LANGUAGES CXX)

include(csCMake)

cs_initialize_project(
  NAMESPACE smokeB
  CXX_STANDARD 17
  DEFAULT_CONFIG Debug Release Paranoid
  DEFAULT_CONFIG_MAPPED RelWithDebInfo
  MAPPED_TO "RelWithDebInfo,Release,"
)

add_subdirectory(smokeB)
