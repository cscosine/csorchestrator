#include <smokeB/smokeB.hpp>
#include <zlib.h>

#include <iostream>

int main() {
  std::cout << "sample(" << smokeb::message() << ") " << (zlibVersion()[0] == ZLIB_VERSION[0]) << "\n";
  return 0;
}
