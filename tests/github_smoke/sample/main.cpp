#include <fmt-eigen/fmt_eigen.h>

#include <Eigen/Core>

int main() {
  fmt::print("sum of {}: {}\n", Eigen::RowVector3i(1, 2, 3), 6);
  return 0;
}
