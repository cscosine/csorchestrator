#include <smokeA/smokeA.hpp>
#include <smokeB/smokeB.hpp>

namespace smokeb {

std::string message() { return "b(" + smokea::message() + ")"; }

} // namespace smokeb
