#pragma once

#include <httplib.h>

namespace taskq {

// Registers all API routes on the given server.
void register_routes(httplib::Server& server);

}  // namespace taskq
