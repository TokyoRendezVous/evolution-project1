#pragma once

namespace taskq {

// While in scope, lets the current thread make the given number of allocations with operator new
// and fails all later ones with std::bad_alloc. Must not be nested.
class FailAllocationsAfter {
 public:
  explicit FailAllocationsAfter(int allowed);
  ~FailAllocationsAfter();
  FailAllocationsAfter(const FailAllocationsAfter&) = delete;
  FailAllocationsAfter& operator=(const FailAllocationsAfter&) = delete;
};

}  // namespace taskq
