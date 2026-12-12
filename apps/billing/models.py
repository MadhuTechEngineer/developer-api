from django.conf import settings
from django.db import models
from django.db.models import Q

class Wallet(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    balance = models.PositiveBigIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.username}'s Wallet - Balance: {self.balance}"

class Transaction(models.Model):
    class TransactionType(models.TextChoices):
        CREDIT = "CREDIT", "Credit"
        DEBIT = "DEBIT", "Debit"
        HOLD = "HOLD", "Hold"
        SETTLEMENT_REFUND = "SETTLEMENT_REFUND", "Settlement Refund"
        FAILURE_REFUND = "FAILURE_REFUND", "Failure Refund"

    wallet = models.ForeignKey(Wallet, on_delete=models.PROTECT)
    transaction_type = models.CharField(max_length=20, choices=TransactionType.choices)
    
    # Strictly positive (> 0); transaction_type controls whether it adds or subtracts
    credit_amount = models.PositiveBigIntegerField()
    balance_after_transaction = models.PositiveBigIntegerField()
    
    money_paid = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=10, default="INR", blank=True)
    reference_id = models.CharField(max_length=100, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(credit_amount__gt=0),
                name="credit_amount_must_be_positive",
            ),
            models.CheckConstraint(
                condition=Q(transaction_type__in=[
                    "CREDIT",
                    "DEBIT",
                    "HOLD",
                    "SETTLEMENT_REFUND",
                    "FAILURE_REFUND",
                ]),
                name="valid_transaction_type",
            ),
        ]

    def __str__(self):
        return f"{self.transaction_type} of {self.credit_amount} for {self.wallet.user.username}"

