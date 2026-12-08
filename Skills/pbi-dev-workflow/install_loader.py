"""Install a thin skill loader; keep the workflow in this checkout only."""

import argparse
from pathlib import Path


SOURCE = Path(__file__).resolve().with_name("SKILL.md")


def render_loader(source: Path) -> str:
    source = source.resolve(strict=True)
    if source.name != "SKILL.md" or not source.is_file():
        raise ValueError("The authoritative source must be a SKILL.md file")
    return (
        "---\n"
        "name: pbi-dev-workflow\n"
        "description: Power BI 开发工作流入口；处理 PBIP/TMDL/PBIR、语义模型、"
        "DAX、报表或数据对账任务时加载仓库中的权威技能。\n"
        "---\n\n"
        "# Power BI 工作流加载入口\n\n"
        "本文件只做加载，不保存工作流副本。执行任务前，必须用 Read 工具完整读取"
        "下面这个绝对路径的文件，并按该文件执行；不要把这里当成完整技能。\n\n"
        f"`{source.as_posix()}`\n\n"
        "若文件不存在或无法读取，停止并说明加载失败，不使用旧副本、记忆或其他"
        "同名技能代替。更新工作流只改上述仓库文件；移动仓库后重新生成此入口。\n"
    )


def install_loader(target: Path) -> Path:
    target = target.expanduser().resolve()
    if target == SOURCE:
        raise ValueError("The loader must not overwrite the authoritative skill")
    content = render_loader(SOURCE)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="Installed skill's SKILL.md path")
    args = parser.parse_args()
    print(install_loader(args.target))


if __name__ == "__main__":
    main()
