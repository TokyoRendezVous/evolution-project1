#include "allocation_failure.hpp"

#include <cstddef>
#include <cstdlib>
#include <new>

namespace {

// Allocations left before failing, or negative to never fail.
thread_local int allocations_left = -1;

void* allocate(std::size_t size) noexcept {
  if (allocations_left == 0) return nullptr;
  if (allocations_left > 0) --allocations_left;
  return std::malloc(size == 0 ? 1 : size);
}

}  // namespace

// These replace the global operators of the whole test program. They stay in their own file so that
// GCC cannot inline only one side of a new/delete pair and report a mismatch. All unaligned forms
// are replaced together because ASan rejects memory from its own operator new in free().
void* operator new(std::size_t size) {
  if (void* memory = allocate(size)) return memory;
  throw std::bad_alloc();
}
void* operator new[](std::size_t size) { return operator new(size); }
void* operator new(std::size_t size, const std::nothrow_t&) noexcept { return allocate(size); }
void* operator new[](std::size_t size, const std::nothrow_t&) noexcept { return allocate(size); }

void operator delete(void* memory) noexcept { std::free(memory); }
void operator delete[](void* memory) noexcept { std::free(memory); }
void operator delete(void* memory, std::size_t) noexcept { std::free(memory); }
void operator delete[](void* memory, std::size_t) noexcept { std::free(memory); }
void operator delete(void* memory, const std::nothrow_t&) noexcept { std::free(memory); }
void operator delete[](void* memory, const std::nothrow_t&) noexcept { std::free(memory); }

namespace taskq {

FailAllocationsAfter::FailAllocationsAfter(int allowed) { allocations_left = allowed; }

FailAllocationsAfter::~FailAllocationsAfter() { allocations_left = -1; }

}  // namespace taskq
