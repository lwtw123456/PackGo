// Copyright (c) 2026 NovaProtect
// Licensed under the MIT License. See third_party/LICENSE.NovaProtect.

#pragma once
// NovaProtect Anti-Debug Module
// Multiple detection layers, configurable strength
//
// Modified by lwtw123456, 2026-12-30: trimmed to a standalone Windows x64
// module with bool-valued check APIs.

namespace np {

// Returns true when a debugger is detected.
bool IsDebuggerDetected();

// Returns true when a virtual machine is detected.
bool IsVirtualMachineDetected();

} // namespace np