#include "core/job.hpp"

#include <gtest/gtest.h>

namespace taskq {
namespace {

TEST(JobStateTest, UsesApiNames) {
  EXPECT_EQ(to_string(JobState::kQueued), "queued");
  EXPECT_EQ(to_string(JobState::kRunning), "running");
  EXPECT_EQ(to_string(JobState::kSucceeded), "succeeded");
  EXPECT_EQ(to_string(JobState::kFailed), "failed");
}

}  // namespace
}  // namespace taskq
