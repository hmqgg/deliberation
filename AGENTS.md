# Project Engineering Preferences & Architectural Guardrails

This file defines engineering principles specifically for **this repository (`deliberation-mcp`)**. Do not leak these preferences into the MCP server's runtime defaults or built-in room prompts.

## Core Principles

- **First Principles & User Value**: Always start from the irreducible user job-to-be-done: a fast, low-friction shared blackboard where heterogeneous LLMs exchange ideas, challenge each other, align, and converge — with a clear live progress view for the human.
- **Mechanism, Not Policy**: Keep `deliberation-mcp` strictly neutral. Never bake dispatch prompt generation, engineering taste rubrics, stance sermons, or setup warnings into the MCP server. Prompting, language, and review philosophy belong to the calling orchestrator and each target repo's own memory.
- **Anti-Overengineering & Anti-Overdefensiveness**:
  - Threat model is a single local developer coordinating cooperative (though fallible) LLMs — never build multi-tenant auth, punitive courtroom gates, or speculative anti-cheat ceremonies.
  - Reject features with high complexity and low real-world leverage (e.g., side-channel translation infrastructure, offline scripted eval harnesses, browser writeable sign-off CRUD, bloated 100KB ADR generators).
- **Simplicity, Elegance & High Maintainability**:
  - Keep the codebase lean, orthogonal, and easy to read in one sitting.
  - Prefer 6–8 crisp tools with minimal schemas and compact responses over sprawling tool surfaces.
  - Keep the Web UI strictly read-only, high-clarity, and focused on real-time reviewer progress, readable discussion threads, and cross-room model stats/leaderboard derived purely from SQLite.
  - Derive state from a single pure source of truth (never conflate historical blind provenance with current latest stance).
