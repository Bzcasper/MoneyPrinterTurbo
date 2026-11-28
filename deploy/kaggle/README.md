# Kaggle GPU workspace

Private, quota-bounded Kaggle notebook for the unified MoneyPrinterTurbo branch. Uses Kaggle GPU T4 x2 where available, checks CUDA, clones the fork, installs locked dependencies, and starts the app on notebook-local WebUI port 8501 and API port 8080. Kaggle sessions are not persistent public application hosting. GPU allocation does not automatically accelerate third-party video API providers.

Authentication remains outside Git. Sign in to Kaggle, enable notebook GPU and set up the Kaggle CLI on the ROG with its supported login/token in a protected config. Do not paste or commit the token.

From the repo run:
KAGGLE_USERNAME=your-kaggle-slug bash deploy/kaggle/launch-kaggle.sh

The script pushes the notebook and starts a GPU run. Then:
kaggle kernels status your-kaggle-slug/moneyprinterturbo-gpu-workspace

Stop idle Kaggle sessions to conserve GPU quota. There is no automatic weight download or paid provider generation. Actual video rendering requires model checkpoints and validated CUDA-capable inference plumbing.
