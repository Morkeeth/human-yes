//! The vault's rules, run against the real compiled module.
use concordium_smart_contract_testing::*;
use concordium_std::{HashSha2256, Reject};
use human_yes_cap::{Error, InitParams, Payment};

const OWNER: AccountAddress = AccountAddress([1; 32]);
const APPROVER: AccountAddress = AccountAddress([2; 32]);
const SELLER: AccountAddress = AccountAddress([3; 32]);
const STRANGER: AccountAddress = AccountAddress([4; 32]);
const SIGNER: Signer = Signer::with_one_key();
const START: Amount = Amount::from_ccd(1000);

fn setup(deposit: u64) -> (Chain, ContractAddress) {
    let mut chain = Chain::new();
    for a in [OWNER, APPROVER, SELLER, STRANGER] {
        chain.create_account(Account::new(a, START));
    }
    let module = module_load_v1("concordium-out/module.wasm.v1").expect("run cargo concordium build first");
    let deployed = chain.module_deploy_v1(SIGNER, OWNER, module).expect("deploy");
    let init = chain
        .contract_init(SIGNER, OWNER, Energy::from(10_000), InitContractPayload {
            amount: Amount::from_ccd(deposit),
            mod_ref: deployed.module_reference,
            init_name: OwnedContractName::new_unchecked("init_human_yes_cap".into()),
            param: OwnedParameter::from_serial(&InitParams { approver: APPROVER, cap: Amount::from_ccd(1) }).unwrap(),
        })
        .expect("init");
    (chain, init.contract_address)
}

fn call(chain: &mut Chain, who: AccountAddress, vault: ContractAddress, name: &str, p: &Payment) -> Result<ContractInvokeSuccess, ContractInvokeError> {
    chain.contract_update(SIGNER, who, Address::Account(who), Energy::from(10_000), UpdateContractPayload {
        amount: Amount::zero(),
        address: vault,
        receive_name: OwnedReceiveName::new_unchecked(format!("human_yes_cap.{name}")),
        message: OwnedParameter::from_serial(p).unwrap(),
    })
}

fn pay(micro: u64, r: u8) -> Payment {
    Payment { to: SELLER, amount: Amount::from_micro_ccd(micro), reference: HashSha2256([r; 32]) }
}

fn err(res: Result<ContractInvokeSuccess, ContractInvokeError>) -> Error {
    let e = res.expect_err("expected the chain to reject");
    let code = match e.kind { ContractInvokeErrorKind::ExecutionError { failure_kind: InvokeFailure::ContractReject { code, .. } } => code, k => panic!("{k:?}") };
    for x in [Error::NotOwner, Error::NotApprover, Error::OverCapNotApproved, Error::ApprovalMismatch, Error::ReferenceUsed, Error::InsufficientFunds, Error::ZeroAmount] {
        if Reject::from(x.clone_kind()).error_code.get() == code { return x; }
    }
    panic!("unexpected code {code}");
}

trait CloneKind { fn clone_kind(&self) -> Error; }
impl CloneKind for Error {
    fn clone_kind(&self) -> Error {
        match self {
            Error::NotOwner => Error::NotOwner, Error::NotApprover => Error::NotApprover,
            Error::OverCapNotApproved => Error::OverCapNotApproved, Error::ApprovalMismatch => Error::ApprovalMismatch,
            Error::ReferenceUsed => Error::ReferenceUsed, Error::InsufficientFunds => Error::InsufficientFunds,
            Error::ZeroAmount => Error::ZeroAmount, _ => Error::Parse,
        }
    }
}

fn seller_balance(chain: &Chain) -> Amount { chain.account_balance_available(SELLER).unwrap() }

#[test]
fn approver_cannot_be_the_owner() {
    let mut chain = Chain::new();
    chain.create_account(Account::new(OWNER, START));
    let module = module_load_v1("concordium-out/module.wasm.v1").unwrap();
    let m = chain.module_deploy_v1(SIGNER, OWNER, module).unwrap();
    let res = chain.contract_init(SIGNER, OWNER, Energy::from(10_000), InitContractPayload {
        amount: Amount::zero(), mod_ref: m.module_reference,
        init_name: OwnedContractName::new_unchecked("init_human_yes_cap".into()),
        param: OwnedParameter::from_serial(&InitParams { approver: OWNER, cap: Amount::from_ccd(1) }).unwrap(),
    });
    assert!(res.is_err());
}

fn alias(a: AccountAddress, n: u8) -> AccountAddress {
    let mut b = a.0;
    b[31] = n;
    AccountAddress(b)
}

#[test]
fn an_alias_of_the_owner_cannot_be_the_approver_or_approve() {
    let mut chain = Chain::new();
    chain.create_account(Account::new(OWNER, START));
    let module = module_load_v1("concordium-out/module.wasm.v1").unwrap();
    let m = chain.module_deploy_v1(SIGNER, OWNER, module).unwrap();
    let res = chain.contract_init(SIGNER, OWNER, Energy::from(10_000), InitContractPayload {
        amount: Amount::zero(), mod_ref: m.module_reference,
        init_name: OwnedContractName::new_unchecked("init_human_yes_cap".into()),
        param: OwnedParameter::from_serial(&InitParams { approver: alias(OWNER, 9), cap: Amount::from_ccd(1) }).unwrap(),
    });
    assert!(res.is_err());
    let (mut chain, v) = setup(10);
    chain.create_account(Account::new(alias(OWNER, 7), START));
    assert_eq!(err(call(&mut chain, alias(OWNER, 7), v, "approve", &pay(1_500_000, 5))), Error::NotApprover);
}

#[test]
fn within_cap_the_owner_pays_once_per_reference() {
    let (mut chain, v) = setup(10);
    call(&mut chain, OWNER, v, "pay", &pay(250_000, 1)).expect("pay");
    assert_eq!(seller_balance(&chain), START + Amount::from_micro_ccd(250_000));
    assert_eq!(err(call(&mut chain, OWNER, v, "pay", &pay(250_000, 1))), Error::ReferenceUsed);
}

#[test]
fn over_cap_needs_the_approver_and_the_exact_payment() {
    let (mut chain, v) = setup(10);
    assert_eq!(err(call(&mut chain, OWNER, v, "pay", &pay(1_500_000, 2))), Error::OverCapNotApproved);
    assert_eq!(err(call(&mut chain, OWNER, v, "approve", &pay(1_500_000, 2))), Error::NotApprover);
    assert_eq!(err(call(&mut chain, STRANGER, v, "approve", &pay(1_500_000, 2))), Error::NotApprover);
    call(&mut chain, APPROVER, v, "approve", &pay(1_500_000, 2)).expect("approve");
    assert_eq!(err(call(&mut chain, OWNER, v, "pay", &pay(1_500_001, 2))), Error::ApprovalMismatch);
    let other = Payment { to: STRANGER, ..pay(1_500_000, 2) };
    assert_eq!(err(call(&mut chain, OWNER, v, "pay", &other)), Error::ApprovalMismatch);
    call(&mut chain, OWNER, v, "pay", &pay(1_500_000, 2)).expect("approved pay");
    assert_eq!(seller_balance(&chain), START + Amount::from_micro_ccd(1_500_000));
    assert_eq!(err(call(&mut chain, OWNER, v, "pay", &pay(1_500_000, 2))), Error::ReferenceUsed);
    assert_eq!(err(call(&mut chain, APPROVER, v, "approve", &pay(1_500_000, 2))), Error::ReferenceUsed);
}

#[test]
fn only_the_owner_pays_and_never_more_than_the_vault_holds() {
    let (mut chain, v) = setup(1);
    assert_eq!(err(call(&mut chain, STRANGER, v, "pay", &pay(250_000, 3))), Error::NotOwner);
    assert_eq!(err(call(&mut chain, APPROVER, v, "pay", &pay(250_000, 3))), Error::NotOwner);
    assert_eq!(err(call(&mut chain, OWNER, v, "pay", &pay(0, 3))), Error::ZeroAmount);
    call(&mut chain, APPROVER, v, "approve", &pay(5_000_000, 4)).expect("approve");
    assert_eq!(err(call(&mut chain, OWNER, v, "pay", &pay(5_000_000, 4))), Error::InsufficientFunds);
}
