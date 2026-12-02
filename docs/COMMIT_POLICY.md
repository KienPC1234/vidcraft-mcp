# Commit policy — tránh bẩn lịch sử (hiệu lực ngay)

Mục tiêu: lịch sử ngắn, mỗi commit là một đơn vị thay đổi hoàn chỉnh,
review được, revert được.

## Luật bắt buộc

1. **Một concern một commit.** `feat(...)`, `fix(...)`, `test:`, `chore:`,
   `docs:` — không trộn refactor + feature + format trong một commit.
2. **Đủ lớn mới commit.** Cấm commit mỗi dòng/sửa lặt vặt. Gom thay đổi
   liên quan + test xanh thành MỘT commit. Sửa review thì
   `git commit --amend` hoặc `git rebase -i` (squash/fixup), không thêm
   commit `fix typo`, `wip`, `tmp`, `debug`.
3. **Cấm commit rác.** Không commit file `*.tmp`, log, cache, artifact build
   (`dist/`, `.venv/`), secret, ảnh/clip test > 2 MB. Test fixture để ở
   `tests/fixtures/`, nhỏ, offline.
4. **Merge bằng squash.** Worktree/branch nhiều commit nhỏ → về master bằng
   `git merge --squash` (1 commit/1 PR). Không fast-forward hàng loạt commit
   noise vào master. Xóa branch sau merge.
5. **Gate xanh mới commit.** `uv run pytest -q` (ít nhất các test liên quan,
   tốt nhất full) + `uv run ruff check src tests` phải pass. Commit message
   ghi rõ phạm vi file + kết quả test.
6. **Không commit hộ khi chưa xong.** Subagent chỉ commit vào branch/worktree
   của mình; coordinator (master) là người duy nhất squash-merge sau khi đủ
   gate. Đang dở thì để working tree, không `commit -m wip`.

## Format

```
<type>(<scope>): <mô tả ngắn>
```

- `feat(timemap): rational source clock + VFR index`
- `fix(store): atomic publish + truncated recovery`
- `test: idempotency replay + conflict`
- `chore(ci): linux+windows wheel smoke`

Body (nếu cần): liệt kê file chính + quyết định + test đã chạy.

## AI git discipline (binding)

AI agent làm việc trong repo này tuân thủ:

1. **Không bao giờ commit lên `master`/`main`.** Chỉ làm việc trên scoped
   branch/worktree của mình.
2. **Không bao giờ `git push`** (remote, release, chi tiêu, đổi license đều
   cần lệnh trực tiếp của user).
3. **Không bao giờ `--no-verify`/`-n`.** Bị hook chặn thì sửa code/message,
   không lách hook. Hook local vẫn lách được nên GitHub là gate cuối.
4. **Chỉ commit khi task protocol yêu cầu checkpoint hoặc user ra lệnh.**
   Mặc định: để diff ở working tree cho user review.
5. **Mọi commit phải xanh gate** (hook `.githooks/` + test liên quan) và
   message đúng chuẩn Conventional Commits.

## Local hooks (Layer 2)

Hook sống trong `.githooks/`, kích hoạt một lần mỗi checkout:

```
git config core.hooksPath .githooks
```

- `pre-commit`: `ruff check` + `mypy src` (nhanh). Full `pytest` do CI giữ;
  chạy local khi cần với `VIDCRAFT_HOOK_PYTEST=1`.
- `commit-msg`: ép `<type>(<scope>): <subject>`, `type` trong
  `feat|fix|refactor|test|chore|docs|perf|revert|ci|build`, dòng đầu `>= 15`
  ký tự, cấm message lười (`wip`, `update`, `fix bug`, ...).

Lưu ý đã kiểm chứng: repo KHÔNG sạch `ruff format` (192 file lệch), nên
hook không ép format — chỉ ép lint+typing vốn đang xanh. Ép format là việc
riêng, làm một lần trong PR format chuyên biệt.

## Quyết định đã bác: cổng `> 500` dòng

Không áp dụng ngưỡng tối thiểu số dòng cho commit. Lý do (evidence):

1. Bốn fix Wave-A vừa qua mỗi commit chỉ 31–86 dòng mà mỗi commit sửa một
   lỗi CI thật — cổng 500 dòng sẽ chặn toàn bộ.
2. Trái `AGENTS.md` ("Small diffs") và chính policy này ("Một concern một
   commit"): ngưỡng dòng khuyến khích nhồi code cho đủ số, khó review,
   khó revert, và chặn hotfix nhỏ hợp lệ.
3. "Đủ lớn mới commit" ở đây nghĩa là: một đơn vị thay đổi hoàn chỉnh +
   test xanh — không phải đếm dòng.

## GitHub gates (Layer 3 — admin UI, không lách được)

`.github/workflows/ci.yml` đã chạy lint+test+wheel smoke trên mọi push/PR —
đó là status check để gắn vào branch protection. Phần còn lại làm bằng tay
một lần (quyền admin, không làm được từ local):

1. Settings → Branches → Add rule cho `master`: bật **Require a pull
   request before merging**, **Require status checks to pass** (chọn job CI).
2. Settings → General → Pull requests: chỉ giữ **Allow squash merging**,
   tắt Merge commit và Rebase merging → `main` luôn 1 commit sạch/PR.
3. Lịch sử đã bẩn trên `main`: giữ nguyên (tránh gãy history chung); bẩn
   trên branch PR: `git reset --soft HEAD~N` → commit lại → push.
