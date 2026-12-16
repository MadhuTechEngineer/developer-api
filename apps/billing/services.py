from django.db import transaction
from django.utils import timezone

from apps.billing.models import Transaction, Wallet
from apps.parser_api.models import ParseJob


class InsufficientCredits(Exception):
    pass


@transaction.atomic
def reserve_job_credits(user, job_id, amount):
    wallet = Wallet.objects.select_for_update().get(user=user)
    if wallet.balance < amount:
        raise InsufficientCredits

    wallet.balance -= amount
    wallet.save(update_fields=["balance", "updated_at"])
    Transaction.objects.create(
        wallet=wallet,
        transaction_type=Transaction.TransactionType.HOLD,
        credit_amount=amount,
        balance_after_transaction=wallet.balance,
        reference_id=f"jobhold_{job_id}",
    )


@transaction.atomic
def settle_job(job_id, extracted_data, credits_charged):
    job = ParseJob.objects.select_for_update().get(id=job_id)
    if job.status != ParseJob.Status.PROCESSING:
        return False
    if (
        not isinstance(credits_charged, int)
        or isinstance(credits_charged, bool)
        or credits_charged < 0
        or credits_charged > job.credits_reserved
    ):
        raise ValueError("The calculated charge exceeds the reserved credits.")

    wallet = Wallet.objects.select_for_update().get(user=job.user)
    refund = job.credits_reserved - credits_charged
    if refund:
        wallet.balance += refund
        wallet.save(update_fields=["balance", "updated_at"])
        Transaction.objects.create(
            wallet=wallet,
            transaction_type=Transaction.TransactionType.SETTLEMENT_REFUND,
            credit_amount=refund,
            balance_after_transaction=wallet.balance,
            reference_id=f"jobsettle_{job.id}",
        )

    job.status = ParseJob.Status.COMPLETED
    job.extracted_data = extracted_data
    job.credits_charged = credits_charged
    job.completed_at = timezone.now()
    job.locked_until = None
    job.save(
        update_fields=[
            "status",
            "extracted_data",
            "credits_charged",
            "completed_at",
            "locked_until",
            "updated_at",
        ]
    )
    return True


@transaction.atomic
def fail_job(job_id, error_message):
    job = ParseJob.objects.select_for_update().get(id=job_id)
    if job.status in (ParseJob.Status.COMPLETED, ParseJob.Status.FAILED):
        return False

    wallet = Wallet.objects.select_for_update().get(user=job.user)
    if job.credits_reserved:
        wallet.balance += job.credits_reserved
        wallet.save(update_fields=["balance", "updated_at"])
        Transaction.objects.create(
            wallet=wallet,
            transaction_type=Transaction.TransactionType.FAILURE_REFUND,
            credit_amount=job.credits_reserved,
            balance_after_transaction=wallet.balance,
            reference_id=f"jobfailure_{job.id}",
        )

    job.status = ParseJob.Status.FAILED
    job.error_message = error_message[:4000]
    job.failed_at = timezone.now()
    job.locked_until = None
    job.save(
        update_fields=[
            "status",
            "error_message",
            "failed_at",
            "locked_until",
            "updated_at",
        ]
    )
    return True
