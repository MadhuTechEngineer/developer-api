from django.db import models

class Wallet(models.Model):
    user = models.OneToOneField('auth.User', on_delete=models.CASCADE)
    balance = models.PositiveIntegerField(default=50)
    updated_at = models.DateTimeField(auto_now=True)

class Transaction(models.Model):

    transaction_types_choices = [
        ('CREDIT', 'Credit'),
        ('DEBIT', 'Debit'),
        ('HOLD', 'Hold'),
        ('SETTLEMENT_REFUND', 'Settlement Refund'),
        ('FAILURE_REFUND', 'Failure Refund'),
    ]
    
    wallet = models.ForeignKey(Wallet, on_delete=models.PROTECT)
    transaction_type = models.CharField(max_length=20, choices=transaction_types_choices)
    credit_amount = models.IntegerField()
    balance_after_transaction = models.PositiveIntegerField()
    money_paid = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=10, null=True, blank=True)
    reference_id = models.CharField(max_length=100, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
