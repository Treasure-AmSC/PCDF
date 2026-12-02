PCDF ntuple bundle
===================

Generated files
---------------
- code/{{PYTHON_NAME}} is the executable converter.
- code/make-manifest.py {{MANIFEST_DESCRIPTION}}
{{SLURM_FILE_LINE}}{{WORKFLOW_FILE_LINE}}- README_SUBMIT.md contains these instructions.
- pcdf-inputs.txt is the input manifest that the workflow creates by default.
- {{OUTPUT_DIR}}/ contains generated Parquet datasets.
- logs/ contains scheduler output and error logs.

Output layout
-------------
All input files share one output directory. For a standard ATLAS filename,
each table is written to:

`<table>/tid=<tid>/fileNumber=<fileNumber>/data.parquet`

Here, `tid` is the ATLAS production task ID. The converter removes leading
zeros from `fileNumber`, so Parquet tools read it as an integer. Each index
column, such as `eventIndex` or `jetIndex`, holds a 64-bit unsigned integer.
Its top 16 bits are the file number, so indices are unique within each `tid`.
Its low 48 bits give the position of the row within its table in that file.

Event rows include `lumiBlock`. When the wizard is set to collision data, the
converter omits simulation-only truth and flavor labels.

For simulation, Event rows also hold `mcChannelNumber` and `weight`, and
`runNumber` is the data run that pileup reweighting assigned to the event.
`weight` is the generator weight times the pileup weight, divided by the
dataset's total generator weight. Multiply it by cross-section, filter
efficiency and luminosity to get expected event counts.

Before converting, the job writes `metadata.yaml` in the output directory. It
holds the totals for each dataset in the manifest (`sumOfWeights`,
`sumOfWeightsSquared`, `nAcceptedEvents`, `nFiles`) and the unit and meaning of
every column. The converter reads only each dataset's `sumOfWeights`, so you can
add your own entries. Convert all files of a dataset in one manifest, because
the total comes from the manifest.

If the filename has no ATLAS task ID and file number, the converter uses the
ROOT UUID stored in the file. A UUID is a 128-bit file ID. The output path is:

`<table>/fileUUIDHigh=<int64>/fileUUIDLow=<int64>/data.parquet`

The two numbers are the high and low halves of the UUID. Together, they keep
all 128 bits, so the output does not need a text UUID column. Each half is a
signed 64-bit integer because more Parquet tools support signed integers. A
negative value still keeps the original bits. It is the two's-complement form
of the same 64-bit value.

Indices in UUID folders are local to the file, because their file number is 0.
Use both UUID fields when you join tables. Renaming or copying the same ROOT file does not change its output
folder.

{{SLURM_SECTION}}
