#pragma once

#include <httplib.h>

#include "core/job_queue.hpp"

namespace taskq {

// Registers all API routes on the given server, and sets its body size limit and error handler.
// The queue must outlive the server.
void register_routes(httplib::Server& server, JobQueue& queue);

}  // namespace taskq
