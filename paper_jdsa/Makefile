TEXBIN := $(HOME)/Library/TinyTeX/bin/universal-darwin
PDFLATEX := $(if $(wildcard $(TEXBIN)/pdflatex),$(TEXBIN)/pdflatex,pdflatex)
BIBTEX := $(if $(wildcard $(TEXBIN)/bibtex),$(TEXBIN)/bibtex,bibtex)

.PHONY: all pdf clean zip

all: pdf

pdf:
	$(PDFLATEX) -interaction=nonstopmode main.tex
	$(BIBTEX) main
	$(PDFLATEX) -interaction=nonstopmode main.tex
	$(PDFLATEX) -interaction=nonstopmode main.tex

zip:
	zip -q -r degro_jdsa_overleaf.zip main.tex refs.bib sn-jnl.cls sn-mathphys-num.bst sn-basic.bst figure/

clean:
	rm -f *.aux *.bbl *.blg *.fdb_latexmk *.fls *.log *.out *.spl *.toc main.pdf degro_jdsa_overleaf.zip
