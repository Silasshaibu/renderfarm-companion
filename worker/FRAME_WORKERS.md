# Local Blender frame workers

Use the frame scheduler version of the dashboard and Companion together. The worker checks for protocol 2 before requesting work. Once a version 2 worker registers, the scheduler excludes older whole-job clients from automatic pickup for that account. Keep the updated Companion running on each participating machine. Do not run the standalone legacy polling script alongside it.

## Add a Windows PC

1. Install Python 3.10 or later with python on PATH, and Blender matching the job's major and minor version. Set RF_PYTHON or BLENDER_PATH if the automatic selection is incorrect.
2. Extract the complete portable package to a private local folder. Start Renderfarm Companion.exe. A paired account on this PC signs in automatically. On another PC use Connect Blender on the dashboard and enter the one-time code in Companion. Never copy a desktop session file to another PC.
3. Use distinct PC names. Set RF_WORKER_NAME before launching to override the hostname. Use letters, digits, underscores, periods and hyphens only.
4. Under Workers online, check Blender version and GPU availability. Save the thread count, GPU eligibility, time limit and pause state for each PC. Settings apply to the next assignment. Pause and wait for Idle or Paused before exiting. RF_DISABLE_WORKER=1 disables startup.
5. Submit a saved Blender scene using Renderfarm with a contiguous range. Workers need access to the dashboard and uploaded assets. Bake simulations before submitting. The scheduler assigns one frame per worker at a time. Each frame stages its own dependencies and verifies hashes.

## Limits and recovery

A CPU thread setting of zero uses Blender's automatic selection. The limit applies to Blender render threads, not total CPU usage. GPU eligibility determines whether GPU jobs can be assigned. It does not cap VRAM or GPU utilization. CPU jobs set Cycles to CPU. The per-frame time limit applies to rendering, excluding transfers.

Workers renew assignments every 20 seconds. After 90 seconds without renewal another eligible worker can reclaim the frame on its next poll. Explicit failures are eligible immediately. At most three attempts are allowed per frame. Late uploads cannot replace accepted outputs. Recovery requires at least one eligible worker to poll. No workers are started in the cloud.

This path supports Blender tree manifests with uploaded Vercel Blob inputs, contiguous nonnegative frames and single PNG outputs. No automatic Windows startup or cross-PC cache synchronization is included. Use trusted projects only.
