//! Post-quantum signatures (ML-DSA, FIPS 204) and the hash Armature uses.

use fips204::traits::{KeyGen, SerDes, Signer, Verifier};
use fips204::{ml_dsa_65, ml_dsa_87};
use sha3::{Digest, Keccak256};

use crate::error::{Error, Result};

fn bad_key() -> Error {
    Error::invalid("the secret key is damaged or is not an ML-DSA-87 or ML-DSA-65 key")
}

/// A new ML-DSA-87 key pair from the system's random source: `(secret, public)`.
pub fn keygen() -> Result<(Vec<u8>, Vec<u8>)> {
    let (public, secret) = ml_dsa_87::KG::try_keygen()
        .map_err(|e| Error::invalid(format!("cannot make a key: {e}")))?;
    Ok((secret.into_bytes().to_vec(), public.into_bytes().to_vec()))
}

/// The public half of a secret key. Its length says which set the key is for.
pub fn public_key(secret: &[u8]) -> Result<Vec<u8>> {
    if let Ok(raw) = <[u8; ml_dsa_87::SK_LEN]>::try_from(secret) {
        let key = ml_dsa_87::PrivateKey::try_from_bytes(raw).map_err(|_| bad_key())?;
        Ok(key.get_public_key().into_bytes().to_vec())
    } else if let Ok(raw) = <[u8; ml_dsa_65::SK_LEN]>::try_from(secret) {
        let key = ml_dsa_65::PrivateKey::try_from_bytes(raw).map_err(|_| bad_key())?;
        Ok(key.get_public_key().into_bytes().to_vec())
    } else {
        Err(bad_key())
    }
}

pub fn sign(secret: &[u8], message: &[u8]) -> Result<Vec<u8>> {
    let fail = |e| Error::invalid(format!("cannot sign: {e}"));
    if let Ok(raw) = <[u8; ml_dsa_87::SK_LEN]>::try_from(secret) {
        let key = ml_dsa_87::PrivateKey::try_from_bytes(raw).map_err(|_| bad_key())?;
        Ok(key.try_sign(message, &[]).map_err(fail)?.to_vec())
    } else if let Ok(raw) = <[u8; ml_dsa_65::SK_LEN]>::try_from(secret) {
        let key = ml_dsa_65::PrivateKey::try_from_bytes(raw).map_err(|_| bad_key())?;
        Ok(key.try_sign(message, &[]).map_err(fail)?.to_vec())
    } else {
        Err(bad_key())
    }
}

/// Anything malformed is simply not a valid signature.
pub fn verify(public: &[u8], message: &[u8], signature: &[u8]) -> bool {
    if let (Ok(key), Ok(sig)) = (
        <[u8; ml_dsa_87::PK_LEN]>::try_from(public),
        <[u8; ml_dsa_87::SIG_LEN]>::try_from(signature),
    ) {
        ml_dsa_87::PublicKey::try_from_bytes(key).is_ok_and(|k| k.verify(message, &sig, &[]))
    } else if let (Ok(key), Ok(sig)) = (
        <[u8; ml_dsa_65::PK_LEN]>::try_from(public),
        <[u8; ml_dsa_65::SIG_LEN]>::try_from(signature),
    ) {
        ml_dsa_65::PublicKey::try_from_bytes(key).is_ok_and(|k| k.verify(message, &sig, &[]))
    } else {
        false
    }
}

pub fn keccak256(data: &[u8]) -> Vec<u8> {
    Keccak256::digest(data).to_vec()
}
