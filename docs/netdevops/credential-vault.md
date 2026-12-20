# NAS management data and credential vault

> **Status:** pending (#265). Sections are filled in as each issue is delivered.

Management access data for each registered NAS (address, protocol, port, vendor) and its device credentials, encrypted at rest.

## 1. Management data per NAS

_Pending (#265)._ Fields, validation and where they are edited.

## 2. Encryption key

_Pending (#265)._ Where the key lives (outside the database), how to generate it, back it up and replace it.

## 3. Storing and using credentials

_Pending (#265)._ Who can set them, why the API never returns them, and which modules read them.

## 4. Audit

_Pending (#265)._ What is logged when a credential is created, changed or used.

## 5. High availability

_Pending (#265)._ How credentials replicate and why the key must exist on the primary.

---

Back to the [NetDevOps guide](README.md).
