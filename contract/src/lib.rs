#![cfg_attr(target_arch = "wasm32", no_std)]
//! Human Yes cap: a buyer's CCD vault on Concordium.
//!
//! The buyer (the account that created the vault) can pay out up to the cap per payment.
//! A payment above the cap needs the approver named at creation to approve that exact
//! payee, amount and reference first, in its own transaction. Each reference pays once.
//! Funds leave the vault only through `pay`, so the chain enforces the cap on them.
use concordium_std::*;

#[derive(Serialize, SchemaType, Clone, Debug, PartialEq, Eq)]
pub struct InitParams {
    pub approver: AccountAddress,
    pub cap: Amount,
}

/// One payment. `reference` is the SHA-256 the buyer application commits to: the evidence
/// seal of its seller check, or the payment hash the approver saw.
#[derive(Serialize, SchemaType, Clone, Debug, PartialEq, Eq)]
pub struct Payment {
    pub to: AccountAddress,
    pub amount: Amount,
    pub reference: HashSha2256,
}

#[derive(Serialize, SchemaType, Clone, Debug, PartialEq, Eq)]
pub struct VaultView {
    pub owner: AccountAddress,
    pub approver: AccountAddress,
    pub cap: Amount,
    pub balance: Amount,
}

#[derive(Serial, DeserialWithState)]
#[concordium(state_parameter = "S")]
pub struct State<S: HasStateApi = StateApi> {
    owner: AccountAddress,
    approver: AccountAddress,
    cap: Amount,
    approved: StateMap<HashSha2256, (AccountAddress, Amount), S>,
    used: StateSet<HashSha2256, S>,
}

#[derive(Serialize, SchemaType, Debug, PartialEq, Eq)]
pub enum Event {
    Paid(Payment, bool),
    Approved(Payment),
}

#[derive(Debug, PartialEq, Eq, Reject, Serialize, SchemaType)]
pub enum Error {
    #[from(ParseError)]
    Parse,
    NotOwner,
    NotApprover,
    ApproverIsOwner,
    OverCapNotApproved,
    ApprovalMismatch,
    ReferenceUsed,
    InsufficientFunds,
    ZeroAmount,
    Log,
    Transfer,
}

impl From<LogError> for Error {
    fn from(_: LogError) -> Self { Error::Log }
}

impl From<TransferError> for Error {
    fn from(_: TransferError) -> Self { Error::Transfer }
}

/// The sender is this account or one of its aliases.
fn is_account(sender: Address, account: &AccountAddress) -> bool {
    matches!(sender, Address::Account(a) if a.is_alias(account))
}

#[init(contract = "human_yes_cap", parameter = "InitParams", event = "Event", error = "Error", payable)]
fn init(ctx: &InitContext, state_builder: &mut StateBuilder, _amount: Amount) -> Result<State, Error> {
    let p: InitParams = ctx.parameter_cursor().get()?;
    // Aliases of one account share their first 29 bytes; an alias of the owner cannot approve.
    if p.approver.is_alias(&ctx.init_origin()) {
        return Err(Error::ApproverIsOwner);
    }
    Ok(State {
        owner: ctx.init_origin(),
        approver: p.approver,
        cap: p.cap,
        approved: state_builder.new_map(),
        used: state_builder.new_set(),
    })
}

/// Anyone can add CCD to the vault.
#[receive(contract = "human_yes_cap", name = "deposit", payable)]
fn deposit(_ctx: &ReceiveContext, _host: &Host<State>, _amount: Amount) -> ReceiveResult<()> { Ok(()) }

/// The named approver approves one exact payment above the cap.
#[receive(contract = "human_yes_cap", name = "approve", parameter = "Payment", error = "Error", mutable, enable_logger)]
fn approve(ctx: &ReceiveContext, host: &mut Host<State>, logger: &mut Logger) -> Result<(), Error> {
    let p: Payment = ctx.parameter_cursor().get()?;
    if !is_account(ctx.sender(), &host.state().approver) {
        return Err(Error::NotApprover);
    }
    if host.state().used.contains(&p.reference) {
        return Err(Error::ReferenceUsed);
    }
    let _ = host.state_mut().approved.insert(p.reference, (p.to, p.amount));
    logger.log(&Event::Approved(p))?;
    Ok(())
}

/// The buyer pays. Above the cap, the payment must match an approval exactly; the approval is used up.
#[receive(contract = "human_yes_cap", name = "pay", parameter = "Payment", error = "Error", mutable, enable_logger)]
fn pay(ctx: &ReceiveContext, host: &mut Host<State>, logger: &mut Logger) -> Result<(), Error> {
    let p: Payment = ctx.parameter_cursor().get()?;
    if !is_account(ctx.sender(), &host.state().owner) {
        return Err(Error::NotOwner);
    }
    if p.amount == Amount::zero() {
        return Err(Error::ZeroAmount);
    }
    if host.state().used.contains(&p.reference) {
        return Err(Error::ReferenceUsed);
    }
    let over = p.amount > host.state().cap;
    if over {
        match host.state_mut().approved.remove_and_get(&p.reference) {
            None => return Err(Error::OverCapNotApproved),
            Some((to, amount)) => {
                if to != p.to || amount != p.amount {
                    return Err(Error::ApprovalMismatch);
                }
            }
        }
    }
    if host.self_balance() < p.amount {
        return Err(Error::InsufficientFunds);
    }
    host.state_mut().used.insert(p.reference);
    host.invoke_transfer(&p.to, p.amount)?;
    logger.log(&Event::Paid(p, over))?;
    Ok(())
}

#[receive(contract = "human_yes_cap", name = "view", return_value = "VaultView")]
fn view(_ctx: &ReceiveContext, host: &Host<State>) -> ReceiveResult<VaultView> {
    let s = host.state();
    Ok(VaultView { owner: s.owner, approver: s.approver, cap: s.cap, balance: host.self_balance() })
}
