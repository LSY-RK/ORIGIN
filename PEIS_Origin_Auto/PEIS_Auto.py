import glob
import os
import re
from collections import defaultdict

import pandas as pd


target_folder = r"C:\Users\이승윤\Desktop\LSV"
save_path = os.path.join(target_folder, "PEIS_Origin_Modified.opju")

PEIS_FILENAME_PATTERNS = (
    re.compile(r"(?P<base>.+?)_PEIS_(?P<scan>\d+)$", re.IGNORECASE),
    re.compile(r"(?P<base>.+?)_(?P<scan>\d+)_PEIS$", re.IGNORECASE),
    re.compile(r"(?P<base>.+?)_PEIS$", re.IGNORECASE),
)


def parse_peis_filename(stem):
    """Return the sample name and scan number from a PEIS filename."""
    for pattern in PEIS_FILENAME_PATTERNS:
        match = pattern.fullmatch(stem)
        if match:
            scan_number = match.groupdict().get("scan")
            return match.group("base"), int(scan_number) if scan_number else 0
    return None


def connect_origin():
    """Attach to Origin, or start it if no usable instance is available."""
    import originpro as op
    import originpro.config as opc

    try:
        op.attach()
    except Exception as attach_error:
        message = str(attach_error).lower()
        is_rpc_error = "rpc" in message or "원격 프로시저" in message

        if is_rpc_error and opc.oext and "_app" in vars(opc.po):
            opc.po._app = None

        try:
            op.set_show(False)
        except Exception as start_error:
            raise RuntimeError(
                "Origin에 연결할 수 없습니다. Origin을 실행한 뒤 다시 시도하세요."
            ) from start_error

    print("Origin 연결 완료")


def force_xy_designations(wks, pattern):
    """Set and verify the repeating X/Y designation pattern."""
    import OriginExt as oe

    ncols = wks.cols
    if ncols <= 0 or ncols % len(pattern) != 0:
        raise RuntimeError(
            f"열 수와 패턴 길이가 맞지 않습니다: 열={ncols}, 패턴={pattern}"
        )

    expected = pattern * (ncols // len(pattern))
    codes = {"X": oe.COLTYPE_X, "Y": oe.COLTYPE_Y}

    for index, axis in enumerate(expected):
        wks.obj.Columns(index).SetType(codes[axis])

    actual = [wks.obj.Columns(index).GetType() for index in range(ncols)]
    wanted = [codes[axis] for axis in expected]
    if actual != wanted:
        raise RuntimeError(
            f"열 속성 검증 실패: {wks.lt_range()}\n"
            f"기대: {wanted}\n실제: {actual}"
        )

    print(f"  {wks.lt_range()}: {expected} 지정 및 검증 완료")


def create_sheet(df, sheet_name, pattern):
    """Create a worksheet, populate labels/data, and set its X/Y pattern."""
    import originpro as op

    wks = op.new_sheet("w", sheet_name)
    if wks is None:
        raise RuntimeError(f"워크시트 생성 실패: {sheet_name}")

    wks.name = sheet_name
    wks.from_df(df)
    for index, labels in enumerate(df.columns):
        wks.set_label(index, str(labels[0]), "L")
        wks.set_label(index, str(labels[1]), "U")
        wks.set_label(index, str(labels[2]), "C")

    force_xy_designations(wks, pattern)
    return wks


def read_mpt_table(file_path):
    """Read an EC-Lab MPT table using its declared header length."""
    with open(file_path, encoding="latin1") as mpt_file:
        for line in mpt_file:
            match = re.match(r"^\s*Nb header lines\s*:\s*(\d+)", line)
            if match:
                header_lines = int(match.group(1))
                break
        else:
            raise ValueError(
                f"MPT 파일에서 헤더 줄 수를 찾을 수 없습니다: {file_path}"
            )

    return pd.read_csv(
        file_path,
        sep=r"\s+",
        skiprows=header_lines,
        header=None,
        encoding="latin1",
    )


def read_peis(file_path, original_name):
    """Read Real Z and -Imaginary Z from the same columns as Nyquist files."""
    raw = read_mpt_table(file_path)
    if raw.shape[1] < 3:
        raise ValueError(
            f"PEIS 데이터에 최소 3열이 필요합니다. 현재: {raw.shape[1]}열"
        )

    real_z = pd.to_numeric(raw.iloc[:, 1], errors="coerce")
    minus_imag_z = pd.to_numeric(raw.iloc[:, 2], errors="coerce")
    valid = real_z.notna() & minus_imag_z.notna()
    real_z = real_z[valid].reset_index(drop=True)
    minus_imag_z = minus_imag_z[valid].reset_index(drop=True)
    if real_z.empty:
        raise ValueError("유효한 Real Z / -Imaginary Z 데이터가 없습니다.")

    df = pd.concat([real_z, minus_imag_z], axis=1)
    df.columns = pd.MultiIndex.from_tuples(
        [
            ("Real Z", "Ω", original_name),
            ("-Imaginary Z", "Ω", original_name),
        ]
    )
    return df


def process_peis_files():
    if not os.path.isdir(target_folder):
        raise FileNotFoundError(f"폴더가 없습니다: {target_folder}")

    mpt_files = sorted(glob.glob(os.path.join(target_folder, "*.mpt")))
    peis_groups = defaultdict(list)
    original_names = {}
    malformed_names = []

    for file_path in mpt_files:
        stem = os.path.splitext(os.path.basename(file_path))[0]
        parsed_name = parse_peis_filename(stem)
        if parsed_name is None:
            if "peis" in stem.casefold():
                malformed_names.append(stem)
            continue

        base_name, scan_number = parsed_name
        group_key = base_name.casefold()
        original_names.setdefault(group_key, base_name)
        peis_groups[group_key].append((scan_number, file_path, stem))

    if malformed_names:
        names = "\n".join(sorted(malformed_names))
        raise ValueError(
            "PEIS 파일명 형식을 확인하세요. 지원 형식은 "
            "<sample>_PEIS_<number>.mpt 또는 "
            "<sample>_<number>_PEIS.mpt 입니다:\n"
            f"{names}"
        )
    if not peis_groups:
        raise FileNotFoundError(
            f"PEIS 파일을 찾을 수 없습니다: {target_folder}"
        )

    peis_data = []
    for group_key, files in peis_groups.items():
        seen_scan_numbers = set()
        scans = []
        for scan_number, file_path, stem in sorted(
            files, key=lambda item: (item[0], item[2].casefold())
        ):
            if scan_number in seen_scan_numbers:
                raise ValueError(
                    f"같은 시료의 PEIS 번호가 중복됩니다: "
                    f"{original_names[group_key]}_{scan_number}"
                )
            seen_scan_numbers.add(scan_number)

            try:
                scan = read_peis(file_path, stem)
            except Exception as error:
                raise RuntimeError(f"PEIS 파일 읽기 실패: {stem}") from error

            scans.append(scan)
            print(f"{stem}: {len(scan)}행 읽기 완료")

        peis_data.append(
            (original_names[group_key], pd.concat(scans, axis=1))
        )

    import originpro as op

    connect_origin()
    try:
        op.new()
        default_book = op.find_book()
        if default_book:
            default_book.destroy()

        for base_name, df_peis in peis_data:
            sheet_name = f"PEIS_{base_name}"
            print(f"\n처리 중: {sheet_name}")
            create_sheet(df_peis, sheet_name, pattern="XY")

        op.save(save_path)
        print(
            f"\n{len(peis_data)}개 PEIS 시트 저장 완료!\n"
            f"파일: {save_path}"
        )
    finally:
        try:
            op.exit()
            print("Origin 종료 완료")
        except Exception as close_error:
            print(f"Origin 종료 요청 실패: {close_error}")


if __name__ == "__main__":
    process_peis_files()
