// Shared by the Clang plugin and the LLVM code generator. Only these small
// observations cross the process boundary. Neither IR nor MIR is printed.
#pragma once

#include "llvm/Config/llvm-config.h"
#include "llvm/IR/DebugInfoMetadata.h"
#include "llvm/IR/InstIterator.h"
#include "llvm/IR/IntrinsicInst.h"
#include "llvm/IR/Module.h"
#include "llvm/Support/JSON.h"
#include "llvm/Support/Path.h"
#include "llvm/Support/raw_ostream.h"
#include "llvm/Target/TargetMachine.h"
#include <cstdlib>
#include <map>
#include <set>
#include <tuple>

namespace ctgrep {
using namespace llvm;

using Location = std::tuple<std::string, unsigned, unsigned>;

inline Location location(const DebugLoc &DL) {
  if (!DL || !DL.getLine() || DL->getFilename().empty())
    return {};
  SmallString<128> Path;
  if (!sys::path::is_absolute(DL->getFilename()))
    Path = DL->getDirectory();
  sys::path::append(Path, DL->getFilename());
  sys::path::remove_dots(Path, true);
  return {Path.str().str(), DL.getLine(), DL.getCol()};
}

inline json::Array at(const Location &L) {
  return json::Array{std::get<0>(L), std::get<1>(L), std::get<2>(L)};
}

inline void emit(json::Object Event) {
  // A process owns its output. The driver keeps it separate from diagnostics.
  const char *File = std::getenv("CTGREP_EVENTS");
  if (!File)
    report_fatal_error("CTGREP_EVENTS must be set by the CTgrep driver");
  static std::error_code EC;
  static raw_fd_ostream OS(File, EC);
  if (EC)
    report_fatal_error(Twine("cannot open CTgrep output: ") + EC.message());
  OS << json::Value(std::move(Event)) << '\n';
  OS.flush();
  if (OS.has_error())
    report_fatal_error("cannot write CTgrep output");
}

inline const Value *branchCondition(const Instruction &I) {
  if (auto *B = dyn_cast<BranchInst>(&I))
    return B->isConditional() ? B->getCondition() : nullptr;
  if (auto *S = dyn_cast<SwitchInst>(&I))
    return S->getCondition();
  if (auto *B = dyn_cast<IndirectBrInst>(&I))
    return B->getAddress();
  return nullptr;
}

using Decisions = std::set<std::pair<Location, std::string>>;

// Coalesce unchanged pass snapshots here, before sending them to Python.
inline void snapshot(StringRef Phase, StringRef Pass, StringRef Function,
                     Decisions Now) {
  static std::map<std::pair<std::string, std::string>, Decisions> Previous;
  auto [It, First] = Previous.try_emplace({Phase.str(), Function.str()});
  auto &Last = It->second;
  if (!First && Last == Now)
    return;
  json::Array Items;
  for (const auto &[L, Decision] : Now)
    Items.push_back(json::Array{at(L), Decision});
  emit(json::Object{{"phase", Phase},
                    {"pass", Pass},
                    {"function", Function},
                    {"decisions", std::move(Items)}});
  Last = std::move(Now);
}

inline void traceIR(StringRef Pass, const Function &F) {
  if (F.isDeclaration())
    return;
  Decisions Now;
  for (const auto &I : instructions(F)) {
    if (!I.getDebugLoc())
      continue;
    if (branchCondition(I))
      Now.emplace(location(I.getDebugLoc()), "conditional branch");
    else if (isa<SelectInst>(I))
      Now.emplace(location(I.getDebugLoc()), "select");
  }
  snapshot("IR", Pass, F.getName(), std::move(Now));
}

void codegen(Module &M, TargetMachine &TM);
} // namespace ctgrep
