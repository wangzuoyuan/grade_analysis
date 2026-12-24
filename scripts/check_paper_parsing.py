"""离线核对试卷解析 JSON（契约 v1）。只读，不连接模型和数据库。

用法：python3 scripts/check_paper_parsing.py 任务.json 返回.json

复用 backend/app/paper_parsing 的共享校验函数（docs/contracts/paper-parsing-v1.md
§7），输出定位到行的错误；未通过时退出码非 0。
"""
import sys
from pathlib import Path


def main(argv):
    if len(argv) != 3:
        raise SystemExit('用法 python3 scripts/check_paper_parsing.py 任务.json 返回.json')
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
    from app.paper_parsing import load_json_file, validate_parsing_result

    try:
        task, task_issues = load_json_file(argv[1])
        payload, payload_issues = load_json_file(argv[2])
    except OSError as exc:
        raise SystemExit(f'未通过，无法读取文件：{exc}')
    for issue in task_issues + payload_issues:
        print(issue)
    if task is None or payload is None:
        raise SystemExit('未通过，文档级解析失败')
    report = validate_parsing_result(task, payload)
    print(report.summary)
    for issue in report.issues:
        print(issue)
    if not report.ok:
        raise SystemExit('未通过')
    print('校验通过。')


if __name__ == '__main__':
    main(sys.argv)
