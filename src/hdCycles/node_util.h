/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "graph/node.h"
#include "config.h"

#include <pxr/base/vt/value.h>

#include <string>

HDCYCLES_NAMESPACE_OPEN_SCOPE

void SetNodeValue(CCL_NS::Node *node, const CCL_NS::SocketType &socket, const VtValue &value);

bool TrySetNodeValue(CCL_NS::Node *node,
                     const CCL_NS::SocketType &socket,
                     const VtValue &value,
                     std::string *diagnostic);

VtValue GetNodeValue(const CCL_NS::Node *node, const CCL_NS::SocketType &socket);

HDCYCLES_NAMESPACE_CLOSE_SCOPE
