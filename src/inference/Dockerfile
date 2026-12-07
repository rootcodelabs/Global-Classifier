# DOCKERFILE for Triton Python Inference Server including Python environment setup

# 26.11 is built on CUDA 13.5: GPU hosts need NVIDIA driver 580 or newer and a
# Turing or newer GPU. Triton falls back to CPU when no GPU is visible.
FROM nvcr.io/nvidia/tritonserver:26.11-py3

COPY requirements.txt requirements.txt
RUN pip3 install --no-cache-dir -r requirements.txt
