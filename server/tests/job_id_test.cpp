#include "core/job_id.hpp"

#include <gtest/gtest.h>

#include <set>
#include <string>

namespace taskq {
namespace {

TEST(JobIdTest, Is32LowercaseHexDigits) {
  for (int i = 0; i < 100; ++i) {
    const std::string id = generate_job_id();
    EXPECT_EQ(id.size(), 32u);
    EXPECT_EQ(id.find_first_not_of("0123456789abcdef"), std::string::npos) << id;
  }
}

TEST(JobIdTest, EveryDigitVariesAndIdsDoNotRepeat) {
  std::set<std::string> ids;
  for (int i = 0; i < 1000; ++i) ids.insert(generate_job_id());
  EXPECT_EQ(ids.size(), 1000u);

  // A digit missing from a position has probability below 1e-25, so this cannot flake.
  for (std::size_t position = 0; position < 32; ++position) {
    std::set<char> digits;
    for (const auto& id : ids) digits.insert(id[position]);
    EXPECT_EQ(digits.size(), 16u) << "position " << position;
  }
}

}  // namespace
}  // namespace taskq
