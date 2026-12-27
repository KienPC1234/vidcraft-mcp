"""P04 versioned template engine (schemas, registry, compiler, preview, service)."""
from vidcraft.templates.compiler import (
    check_compatibility,
    compile_template,
    compile_template_for_project,
    resolve_compatible_template,
    resolve_overrides,
)
from vidcraft.templates.preview import render_template_preview
from vidcraft.templates.registry import (
    TemplateRegistry,
    builtin_registry,
    get_template,
    list_templates,
)
from vidcraft.templates.schema import (
    CompilationResult,
    CompileContext,
    CompatibilityResult,
    TemplateSpec,
)

__all__ = [
    "CompilationResult",
    "CompileContext",
    "CompatibilityResult",
    "TemplateRegistry",
    "TemplateSpec",
    "builtin_registry",
    "check_compatibility",
    "compile_template",
    "compile_template_for_project",
    "get_template",
    "list_templates",
    "render_template_preview",
    "resolve_compatible_template",
    "resolve_overrides",
]
