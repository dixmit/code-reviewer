"""Create a PENDING (draft) review on GitHub. Never submits it."""


def post_pending_review(pr, head_sha, body, comments):
    review = pr.create_review(
        commit=pr.base.repo.get_commit(head_sha),
        body=body,
        # No `event` => the review stays PENDING for a human to submit.
        comments=[
            {"path": c["path"], "line": c["line"], "side": "RIGHT", "body": c["body"]}
            for c in comments
        ],
    )
    return review.html_url
