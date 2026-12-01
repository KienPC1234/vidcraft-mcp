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
