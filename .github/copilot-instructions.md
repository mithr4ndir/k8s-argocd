# AI Agent Instructions for k8s-argocd

The instructions for all agents are in [AGENTS.md](../AGENTS.md). Read that file first.

In short: ArgoCD deploys `environments/dev` from `main`, so change git and never run
`kubectl apply`. Edit `values.yaml` and run `make all` instead of editing rendered manifests.
Never commit secrets. This repository is public.
