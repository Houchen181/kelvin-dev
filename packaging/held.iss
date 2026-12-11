; Included by kelvin.iss (and by the test installer in tests/test_lightfield_quit_2026_12_10.py).
;
; Before installing over a Kelvin that is there, a file of it that a program still has open or mapped is moved aside:
; renamed to <name>.held-<time> and copied back, so the installer replaces the copy and the program keeps the old one.
; Field report 2026-12-10: LightField's host, started by Kelvin, was ended but stuck in a camera driver with two of
; Kelvin's DLLs mapped; a process like that runs no more code and can't be closed, so Windows' Restart Manager couldn't
; close it, and the silent update gave up (0.3.56 to 0.3.57). The moved files are listed, relative to {app}, in
; {app}\held-files.txt; Kelvin deletes them once nothing holds them (updater.free_held).
; Setup calls PrepareToInstall before it looks for programs using the files it replaces.

[Code]
const
  KelvinGenericWrite = $40000000;
  KelvinOpenExisting = 3;
  KelvinDirectory = $10;
  KelvinReparsePoint = $400;

function KelvinCreateFile(lpFileName: String; dwDesiredAccess, dwShareMode, lpSecurityAttributes,
  dwCreationDisposition, dwFlagsAndAttributes, hTemplateFile: Cardinal): Integer;
  external 'CreateFileW@kernel32.dll stdcall';

function KelvinCloseHandle(hObject: Integer): Integer;
  external 'CloseHandle@kernel32.dll stdcall';

// Whether a program has this file open or mapped: it can't be opened to write, alone. Err: Windows' error.
function KelvinInUse(const Path: String; var Err: Integer): Boolean;
var
  H: Integer;
begin
  Result := False;
  Err := 0;
  H := KelvinCreateFile(Path, KelvinGenericWrite, 0, 0, KelvinOpenExisting, 0, 0);
  if H = -1 then begin
    Err := DLLGetLastError;
    // a sharing or lock violation, a mapped file, or no access (a running program's image)
    Result := (Err = 32) or (Err = 33) or (Err = 1224) or (Err = 5);
  end else
    KelvinCloseHandle(H);
end;

procedure KelvinMoveAside(const Root, Rel, Stamp: String; var Moved: Integer);
var
  FindRec: TFindRec;
  Name, Path, Held: String;
  Err: Integer;
  Listed: TArrayOfString;
begin
  SetArrayLength(Listed, 1);
  if not FindFirst(AddBackslash(Root) + Rel + '*', FindRec) then
    exit;
  try
    repeat
      Name := FindRec.Name;
      if (Name <> '.') and (Name <> '..') then begin
        Path := AddBackslash(Root) + Rel + Name;
        if (FindRec.Attributes and KelvinDirectory) <> 0 then begin
          // never into a junction or a folder's link: it leads out of {app}, or back into it for ever
          if (FindRec.Attributes and KelvinReparsePoint) = 0 then
            KelvinMoveAside(Root, Rel + Name + '\', Stamp, Moved);
        end else if (Pos('.held-', Lowercase(Name)) = 0) and (CompareText(Rel + Name, 'held-files.txt') <> 0) and
                KelvinInUse(Path, Err) then begin
          Held := Path + '.held-' + Stamp;
          if not RenameFile(Path, Held) then
            Log(Format('Kelvin: %s is in use (Windows error %d) and could not be moved aside', [Path, Err]))
          else if not FileCopy(Held, Path, True) then begin
            // (no line here may start with a bracket: Inno Setup would take it for a section's name)
            Log(Format('Kelvin: %s is in use (Windows error %d); it could not be copied back, so it was put back', [
              Path, Err]));
            RenameFile(Held, Path);
          end else begin
            Log(Format('Kelvin: moved aside %s, in use (Windows error %d): a program that can''t end may still have it', [
              Path, Err]));
            Listed[0] := Rel + Name + '.held-' + Stamp;   // as UTF-8, whatever this Windows's code page
            SaveStringsToUTF8File(AddBackslash(Root) + 'held-files.txt', Listed, True);
            Moved := Moved + 1;
          end;
        end;
      end;
    until not FindNext(FindRec);
  finally
    FindClose(FindRec);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Moved: Integer;
begin
  Result := '';
  Moved := 0;
  try
    if DirExists(ExpandConstant('{app}')) then begin
      KelvinMoveAside(ExpandConstant('{app}'), '', GetDateTimeString('yyyymmddhhnnss', #0, #0), Moved);
      Log(Format('Kelvin: files in use moved aside: %d', [Moved]));
    end;
  except
    Log('Kelvin: moving aside the files in use failed: ' + GetExceptionMessage);
  end;
end;
